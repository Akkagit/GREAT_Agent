"""Bind shared skills at request acceptance and mount only the frozen versions."""
import asyncio
import json

from great_agent.skills.errors import SkillError


class TurnSkills:
    def __init__(self, library, scope, requested):
        self.library = library
        self.scope = scope
        self.requested = requested
        self.snapshot = []

    def matches(self, snapshot):
        return self.requested is None or self.requested == [entry['id'] for entry in snapshot]

    def freeze(self, session):
        if self.library is None:
            if self.requested:
                raise SkillError('skills_unavailable', '共享技能库尚未配置。', 503)
        elif session.get_bind().dialect.name == "postgresql":
            self.snapshot = self.library.stage_turn_selection(session.connection(), self.scope, self.requested)
        elif self.requested is None:
            self.snapshot = self.library.freeze_selection(self.scope)
        else:
            # Explicit selection and run acceptance share a SQLite transaction.
            # Close this physical connection afterwards to release its attachment.
            connection = session.connection()
            connection.detach()
            self.snapshot = self.library.stage_turn_selection(connection, self.scope, self.requested)
        return self.snapshot

    def engine_options(self):
        return runtime_options(self.library, self.snapshot)


def runtime_options(library, snapshot):
    if not snapshot:
        return {}
    if library is None:
        raise SkillError('skills_unavailable', '无法读取本轮已固定的技能版本。', 503)
    return {'skill_runtime': library.runtime(snapshot)}


def skill_reference_reader(runtime, *, account=None, checkpoint=None):
    async def read_skill_reference(skill_id: str, path: str, start_line: int = 1, max_lines: int = 120):
        """Read reference text in a selected skill by its ID and package-relative path."""
        arguments = dict(skill_id=skill_id, path=path, start_line=start_line, max_lines=max_lines)
        try:
            result = await asyncio.to_thread(runtime.read_reference, **arguments)
        except SkillError as error:
            result = {'error': error.code, 'message': str(error)}
        if checkpoint:
            result = await checkpoint(arguments, result)
        encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
        if account:
            account(encoded)
        return encoded
    return read_skill_reference
