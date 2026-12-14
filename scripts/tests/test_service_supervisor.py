"""Service lifecycle decisions without starting services or sending notifications."""
from scripts.service_supervisor_core import Supervisor


def snapshot(**overrides):
    result = {r: dict(running=True, healthy=True) for r in Supervisor.ROLES}
    for role, value in overrides.items():
        result[role].update(value)
    return result


def test_maintenance_never_recovers_or_alerts():
    core = Supervisor()
    bad = snapshot(api=dict(running=False, healthy=False))
    assert core.tick(0, False, bad) == ([], [])
    assert core.tick(300, False, bad) == ([], [])
    assert core.tick(301, True, bad)[0] == [('start', 'api')]


def test_only_failed_role_is_restarted_with_backoff_and_budget():
    core = Supervisor()
    bad = snapshot(api=dict(running=False, healthy=False))
    assert core.tick(0, True, bad)[0] == [('start', 'api')]
    assert core.tick(4, True, bad)[0] == []
    assert core.tick(5, True, bad)[0] == [('start', 'api')]
    assert core.tick(19, True, bad)[0] == []
    assert core.tick(20, True, bad)[0] == [('start', 'api')]
    assert core.tick(70, True, bad)[0] == []
    assert core.roles['api']['reason'] == 'restart_budget_exhausted'
    assert core.tick(601, True, bad)[0] == [('start', 'api')]


def test_worker_block_does_not_block_api():
    core = Supervisor()
    bad = snapshot(api=dict(running=False, healthy=False),
                   **{'research-worker': dict(running=False, healthy=False, blocked='unknown_model_outcome')})
    assert core.tick(0, True, bad)[0] == [('start', 'api')]


def test_pid_conflict_never_acts():
    core = Supervisor()
    bad = snapshot(api=dict(running=False, healthy=False, blocked='identity_mismatch'))
    assert core.tick(300, True, bad)[0] == []


def test_api_startup_grace_and_inflight_tasks_prevent_restart():
    core = Supervisor()
    bad = snapshot(api=dict(healthy=False, restart_safe=False))
    assert core.tick(0, True, bad)[0] == []
    assert core.tick(121, True, bad)[0] == []
    bad['api']['restart_safe'] = True
    assert core.tick(122, True, bad)[0] == [('restart', 'api')]


def test_tunnel_recovers_forever_at_capped_frequency():
    core = Supervisor()
    bad = snapshot(**{'research-tunnel': dict(running=False, healthy=False)})
    for now in (0, 5, 20, 50, 110, 170):
        assert core.tick(now, True, bad)[0] == [('start', 'research-tunnel')]
    assert core.tick(180, True, bad)[0] == []


def test_outage_alert_is_delayed_deduplicated_persisted_and_recovery_once():
    core = Supervisor()
    bad = snapshot(api=dict(running=False, healthy=False))
    assert core.tick(0, True, bad)[1] == []
    assert core.tick(59, True, bad)[1] == []
    assert core.tick(60, True, bad)[1] == [('outage', 'api')]
    core = Supervisor(core.export())
    assert core.tick(90, True, bad)[1] == []
    assert core.tick(100, True, snapshot())[1] == [('recovery', 'api')]
    assert core.tick(110, True, snapshot())[1] == []


def test_maintenance_discards_pending_outage_and_budget():
    core = Supervisor()
    bad = snapshot(api=dict(running=False, healthy=False))
    core.tick(0, True, bad)
    core.tick(60, True, bad)
    core.tick(61, False, bad)
    assert core.tick(62, True, snapshot()) == ([], [])


def test_alive_unhealthy_restart_receives_a_new_grace_period():
    core = Supervisor()
    bad = snapshot(api=dict(healthy=False))
    core.tick(0, True, bad)
    assert core.tick(120, True, bad)[0] == [('restart', 'api')]
    assert core.tick(130, True, bad)[0] == []
    assert core.tick(240, True, bad)[0] == [('restart', 'api')]
