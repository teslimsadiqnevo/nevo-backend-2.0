from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.ai_gateway.service import AiGatewayService
from nevo.attention_flags.repositories import SqlAlchemyAttentionFlagRepository
from nevo.attention_flags.service import AttentionFlagDetectionService


def build_attention_flag_detection_service(
    sessions: async_sessionmaker[AsyncSession],
    gateway: AiGatewayService,
) -> AttentionFlagDetectionService:
    return AttentionFlagDetectionService(
        repository=SqlAlchemyAttentionFlagRepository(sessions),
        gateway=gateway,
    )
