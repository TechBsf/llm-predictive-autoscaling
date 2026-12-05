import loadgen


def test_day_baseline_follows_knots():
    period = 900
    for phase, users in loadgen.DAY_KNOTS:
        assert loadgen.day_baseline(phase * period, period) == users
    # Périodique : même heure de la « journée », même charge.
    assert loadgen.day_baseline(100, period) == loadgen.day_baseline(100 + 5 * period, period)


def test_day_schedule_is_reproducible_and_bounded():
    a, _, spikes_a = loadgen.day_schedule(900, 1800, 7, 0.4, 4, 2, 60, 8)
    b, _, spikes_b = loadgen.day_schedule(900, 1800, 7, 0.4, 4, 2, 60, 8)
    assert spikes_a == spikes_b and len(spikes_a) == 2
    t0 = 1_800_000_000.0
    users = [a(e, t0 + e) for e in range(0, 1800, 15)]
    assert users == [b(e, t0 + e) for e in range(0, 1800, 15)]
    assert all(0 <= u <= 8 for u in users)


def test_steps_schedule():
    users_at, total = loadgen.steps_schedule(loadgen.parse_steps("1:60,6:300,0:300"))
    assert total == 660
    assert users_at(0, 0) == 1 and users_at(61, 0) == 6 and users_at(400, 0) == 0
