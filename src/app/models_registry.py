"""Single import point for every module's SQLAlchemy models.

alembic/env.py imports this file before reading Base.metadata, so autogenerate sees all tables.
Each module that introduces models MUST add its import here (see docs/BACKEND_CONVENTIONS.md).
"""

from src.core.database import Base
from src.core.domain_events import DomainEventRecord  # noqa: F401
from src.core.instance import InstanceRecord  # noqa: F401
from src.core.operating import OperatingModeRecord  # noqa: F401
from src.core.probes import HealthProbeRecord  # noqa: F401
from src.core.usage import UsageMonthRecord  # noqa: F401
from src.modules.ai.models import AiUsageMonth, AiUserUsage  # noqa: F401
from src.modules.auth.models import (  # noqa: F401
    AuthAttempt,
    AuthInvitation,
    AuthSession,
    AuthToken,
    RefreshToken,
    UserIdentity,
)
from src.modules.building_settings.models import BuildingSettingChange, BuildingSettingRecord  # noqa: F401
from src.modules.chat.models import ChatMessage  # noqa: F401
from src.modules.communication.models import Comment, EmergencyAck, Post  # noqa: F401
from src.modules.documents.models import Document  # noqa: F401
from src.modules.files.models import FileAlert, StoredFile  # noqa: F401
from src.modules.governance.models import (  # noqa: F401
    Ballot,
    BallotAnswer,
    BallotRevision,
    Poll,
    PollElector,
    PollOption,
    PollQuestion,
)
from src.modules.issues.models import Issue, IssueFollower, IssueStatusChange  # noqa: F401
from src.modules.maintenance.models import LogEntry, Occurrence, Task  # noqa: F401
from src.modules.meters.models import (  # noqa: F401
    MeterDevice,
    MeterReading,
    MeterReadingLog,
    ReadingPeriod,
)
from src.modules.notifications.models import ChannelBinding, Delivery, Preference  # noqa: F401
from src.modules.property.models import (  # noqa: F401
    Apartment,
    ApartmentMembership,
    Building,
    BuildingRegistryRecord,
    RegistryCallDay,
    User,
)
from src.modules.translation.models import TranslationCacheRow  # noqa: F401

__all__ = ["Base"]
