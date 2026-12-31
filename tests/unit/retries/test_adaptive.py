from botocore.retries import adaptive, bucket, standard, throttling
from tests import mock, unittest


class FakeClock(bucket.Clock):
    def __init__(self, timestamp_sequences):
        self.timestamp_sequences = timestamp_sequences
        self.sleep_call_amounts = []

    def sleep(self, amount):
        self.sleep_call_amounts.append(amount)

    def current_time(self):
        return self.timestamp_sequences.pop(0)


class TestCanCreateRetryHandler(unittest.TestCase):
    def test_can_register_retry_handler(self):
        client = mock.Mock()
        limiter = adaptive.register_retry_handler(client)
        self.assertEqual(
            client.meta.events.register.call_args_list,
            [
                mock.call('before-send', limiter.on_sending_request),
                mock.call('needs-retry', limiter.on_receiving_response),
            ],
        )


class TestClientRateLimiter(unittest.TestCase):
    def setUp(self):
        self.timestamp_sequences = [0]
        self.clock = FakeClock(self.timestamp_sequences)
        self.token_bucket = mock.Mock(spec=bucket.TokenBucket)
        self.rate_adjustor = mock.Mock(spec=throttling.CubicCalculator)
        self.rate_clocker = mock.Mock(spec=adaptive.RateClocker)
        self.throttling_detector = mock.Mock(
            spec=standard.ThrottlingErrorDetector
        )

    def create_client_limiter(self):
        rate_limiter = adaptive.ClientRateLimiter(
            rate_adjustor=self.rate_adjustor,
            rate_clocker=self.rate_clocker,
            token_bucket=self.token_bucket,
            throttling_detector=self.throttling_detector,
            clock=self.clock,
        )
        return rate_limiter

    def test_bucket_bucket_acquisition_only_if_enabled(self):
        rate_limiter = self.create_client_limiter()
        rate_limiter.on_sending_request(request=mock.sentinel.request)
        self.assertFalse(self.token_bucket.acquire.called)

    def test_token_bucket_enabled_on_throttling_error(self):
        rate_limiter = self.create_client_limiter()
        self.throttling_detector.is_throttling_error.return_value = True
        self.rate_clocker.record.return_value = 21
        self.rate_adjustor.error_received.return_value = 17
        rate_limiter.on_receiving_response()
        # Now if we call on_receiving_response we should try to acquire
        # token.
        self.timestamp_sequences.append(1)
        rate_limiter.on_sending_request(request=mock.sentinel.request)
        self.assertTrue(self.token_bucket.acquire.called)

    def test_max_rate_updated_on_success_response(self):
        rate_limiter = self.create_client_limiter()
        self.throttling_detector.is_throttling_error.return_value = False
        self.rate_adjustor.success_received.return_value = 20
        self.rate_clocker.record.return_value = 21
        rate_limiter.on_receiving_response()
        self.assertEqual(self.token_bucket.max_rate, 20)

    def test_max_rate_cant_exceed_20_percent_max(self):
        rate_limiter = self.create_client_limiter()
        self.throttling_detector.is_throttling_error.return_value = False
        # So if our actual measured sending rate is 20 TPS
        self.rate_clocker.record.return_value = 20
        # But the rate adjustor is telling us to go up to 100 TPS
        self.rate_adjustor.success_received.return_value = 100

        # The most we should go up is 2.0 * 20
        rate_limiter.on_receiving_response()
        self.assertEqual(self.token_bucket.max_rate, 2.0 * 20)


class SteppedTime:
    """Stands in for the time module: the wall clock can be set back."""

    def __init__(self):
        self.elapsed = 0.0
        self.wall_offset = 1_700_000_000.0

    def monotonic(self):
        return 1000.0 + self.elapsed

    def time(self):
        return self.wall_offset + self.elapsed

    def sleep(self, amount):
        self.elapsed += amount


class TestClientRateLimiterWallClockSetBack(unittest.TestCase):
    # Setting the system clock back is not time passing, so it must not
    # change the token bucket or the learned send rate.

    def run_limiter(self, before_step, set_back, after_step):
        fake_time = SteppedTime()
        with mock.patch.object(bucket, 'time', fake_time):
            clock = bucket.Clock()
            token_bucket = bucket.TokenBucket(max_rate=1, clock=clock)
            detector = mock.Mock(spec=standard.ThrottlingErrorDetector)
            limiter = adaptive.ClientRateLimiter(
                rate_adjustor=throttling.CubicCalculator(
                    starting_max_rate=0, start_time=clock.current_time()
                ),
                rate_clocker=adaptive.RateClocker(clock),
                token_bucket=token_bucket,
                throttling_detector=detector,
                clock=clock,
            )

            def receive(responses):
                for interval, throttled in responses:
                    fake_time.elapsed += interval
                    detector.is_throttling_error.return_value = throttled
                    limiter.on_receiving_response()

            receive(before_step)
            fake_time.wall_offset -= set_back
            receive(after_step)
            return (
                token_bucket.available_capacity,
                token_bucket.max_rate,
            )

    def assert_set_back_changes_nothing(self, before_step, after_step):
        expected = self.run_limiter(before_step, 0, after_step)
        actual = self.run_limiter(before_step, 30, after_step)
        self.assertEqual(actual, expected)

    def test_set_back_before_first_throttle(self):
        # 10 seconds of successes at 20 requests per second, then the
        # clock is set back and the first throttle arrives.
        self.assert_set_back_changes_nothing(
            before_step=[(0.05, False)] * 200,
            after_step=[(0.05, True)],
        )

    def test_set_back_right_after_throttle(self):
        self.assert_set_back_changes_nothing(
            before_step=(
                [(0.05, False)] * 200 + [(0.05, True)] + [(0.05, False)] * 100
            ),
            after_step=[(0.05, False)],
        )

    def test_set_back_long_after_throttle(self):
        # An hour of successes at 1 request per second after a throttle.
        self.assert_set_back_changes_nothing(
            before_step=(
                [(0.05, False)] * 200 + [(0.05, True)] + [(1, False)] * 3600
            ),
            after_step=[(1, False)],
        )


class TestRateClocker(unittest.TestCase):
    def setUp(self):
        self.timestamp_sequences = [0]
        self.clock = FakeClock(self.timestamp_sequences)
        self.rate_measure = adaptive.RateClocker(self.clock)
        self.smoothing = 0.8

    def test_initial_rate_is_0(self):
        self.assertEqual(self.rate_measure.measured_rate, 0)

    def test_time_updates_if_after_bucket_range(self):
        self.timestamp_sequences.append(1)
        # This should be 1 * 0.8 + 0 * 0.2, or just 0.8
        self.assertEqual(self.rate_measure.record(), 0.8)

    def test_can_measure_constant_rate(self):
        # Timestamps of 1 every second indicate a rate of 1 TPS.
        self.timestamp_sequences.extend(range(1, 21))
        for _ in range(20):
            self.rate_measure.record()
        self.assertAlmostEqual(self.rate_measure.measured_rate, 1)

    def test_uses_smoothing_to_favor_recent_weights(self):
        self.timestamp_sequences.extend(
            [
                1,
                1.5,
                2,
                2.5,
                3,
                3.5,
                4,
                # If we now wait 10 seconds (.1 TPS),
                # our rate is somewhere between 2 TPS and .1 TPS.
                14,
            ]
        )
        for _ in range(7):
            self.rate_measure.record()
        # We should almost be at 2.0 but not quite.
        self.assertGreaterEqual(self.rate_measure.measured_rate, 1.99)
        self.assertLessEqual(self.rate_measure.measured_rate, 2.0)
        # With our last recording we now drop down between 0.1 and 2
        # depending on our smoothing factor.
        self.rate_measure.record()
        self.assertGreaterEqual(self.rate_measure.measured_rate, 0.1)
        self.assertLessEqual(self.rate_measure.measured_rate, 2.0)

    def test_noop_when_delta_t_is_0(self):
        self.timestamp_sequences.extend([1, 1, 1, 2, 3])
        for _ in range(5):
            self.rate_measure.record()
        self.assertGreaterEqual(self.rate_measure.measured_rate, 1.0)

    def test_times_are_grouped_per_time_bucket(self):
        # Using our default of 0.5 time buckets, we have:
        self.timestamp_sequences.extend(
            [
                0.1,
                0.2,
                0.3,
                0.4,
                0.49,
            ]
        )
        for _ in range(len(self.timestamp_sequences)):
            self.rate_measure.record()
        # This is showing the tradeoff we're making with measuring rates.
        # we're currently in the window from 0 <= x < 0.5, which means
        # we use the rate from the previous bucket, which is 0:
        self.assertEqual(self.rate_measure.measured_rate, 0)
        # However if we now add a new measurement that's in the next
        # time bucket  0.5 <= x < 1.0
        # we'll use the range from the previous bucket:
        self.timestamp_sequences.append(0.5)
        self.rate_measure.record()
        # And our previous bucket will be:
        # 12 * 0.8 + 0.2 * 0
        self.assertEqual(self.rate_measure.measured_rate, 12 * 0.8)
