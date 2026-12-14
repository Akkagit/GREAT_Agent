"""Pure, persisted recovery policy. No process, network or notification side effects."""
from copy import deepcopy


class Supervisor:
    ROLES = ('api', 'research-worker', 'research-tunnel')
    BACKOFF = (5, 15, 30, 60)

    def __init__(self, saved=None):
        self.roles = {role: self.fresh() for role in self.ROLES}
        if saved:
            for role in self.ROLES:
                self.roles[role].update(saved.get(role, {}))

    @staticmethod
    def fresh():
        return dict(bad_since=None, alerted=False, attempts=[], failures=0,
                    next_attempt=0, grace_until=0, reason='')

    def export(self):
        return deepcopy(self.roles)

    def tick(self, now, enabled, observations):
        actions, notifications = [], []
        if not enabled:
            self.roles = {role: self.fresh() for role in self.ROLES}
            return actions, notifications
        for role in self.ROLES:
            obs, state = observations[role], self.roles[role]
            state['attempts'] = [t for t in state['attempts'] if now - t < 600]
            if obs['healthy']:
                if state['alerted']:
                    notifications.append(('recovery', role))
                attempts = state['attempts']
                self.roles[role] = self.fresh()
                self.roles[role]['attempts'] = attempts
                continue
            if state['bad_since'] is None:
                state['bad_since'] = now
            if now - state['bad_since'] >= 60 and not state['alerted']:
                notifications.append(('outage', role))
                state['alerted'] = True
            state['reason'] = obs.get('blocked', '')
            if state['reason']:
                continue
            if role != 'research-tunnel' and len(state['attempts']) >= 3:
                state['reason'] = 'restart_budget_exhausted'
                continue
            if now < state['next_attempt']:
                continue
            if obs['running']:
                grace = 120 if role == 'api' else 60
                if now < max(state['bad_since'] + grace, state['grace_until']):
                    state['reason'] = 'startup_grace'
                    continue
                if not obs.get('restart_safe', True):
                    state['reason'] = 'active_work_requires_review'
                    continue
            action = 'restart' if obs['running'] else 'start'
            actions.append((action, role))
            state['attempts'].append(now)
            delay = self.BACKOFF[min(state['failures'], len(self.BACKOFF) - 1)]
            state['failures'] += 1
            state['next_attempt'] = now + delay
            state['grace_until'] = now + (120 if role == 'api' else 60)
        return actions, notifications
