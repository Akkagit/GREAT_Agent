"""PG projection uses a separate registry so the historic SQLite schema stays frozen."""

from sqlalchemy import BigInteger, Column, Float, Text
from sqlalchemy.orm import DeclarativeBase

from .identity import join_identity, split_identity


class Base(DeclarativeBase):
    pass


class PgRun(Base):
    __tablename__ = "conversation_runs"
    id = Column(Text, primary_key=True)
    conversation_id = Column(Text)
    request_id = Column(Text)
    identity_version = Column(BigInteger)
    identity_kind = Column(Text)
    identity_payload = Column(Text)
    status = Column(Text)
    lease_until = Column(Float)
    owner_pid = Column(BigInteger)
    response_json = Column(Text)
    error_category = Column(Text)
    proposal_id = Column(Text)

    @property
    def input_text(self):
        return join_identity(
            self.identity_version, self.identity_kind, self.identity_payload
        )

    @input_text.setter
    def input_text(self, value):
        self.identity_version, self.identity_kind, self.identity_payload = (
            split_identity(value)
        )


def run_type(session):
    if session.get_bind().dialect.name == "postgresql":
        return PgRun
    from great_agent.db.conversation_models import ConversationRunModel

    return ConversationRunModel
