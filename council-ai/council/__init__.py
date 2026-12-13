"""Council AI — multi-model deliberation framework."""

from .config import build_from_dict, build_middleware_stack, build_quick, load_config
from .counselor import Counselor
from .memory import ConversationMemory
from .middleware import Middleware, MiddlewareStack
from .models import TurnRecord
from .orchestrator import DeliberationResult, Orchestrator, SynthesisStrategy
from .packs import PACK_REGISTRY, list_packs, load_pack
from .providers import available_providers, create_provider
from .providers.base import CompletionResult, Message, ProviderConfig
from .resources import Budget
from .synthesis import (
    SYNTHESIS_PROMPT,
    ConsensusChecker,
    RankedSynthesizer,
    SingleSynthesizer,
    SynthesisEngine,
    VotingSynthesizer,
    build_synthesis_engine,
)
from .usage import COST_TABLE, CounselorUsage, TokenUsage, calculate_cost

__version__ = "1.0.0"

__all__ = [
    "COST_TABLE",
    "PACK_REGISTRY",
    "SYNTHESIS_PROMPT",
    "Budget",
    "CompletionResult",
    "ConsensusChecker",
    "ConversationMemory",
    "Counselor",
    "CounselorUsage",
    "DeliberationResult",
    "Message",
    "Middleware",
    "MiddlewareStack",
    "Orchestrator",
    "ProviderConfig",
    "RankedSynthesizer",
    "SingleSynthesizer",
    "SynthesisEngine",
    "SynthesisStrategy",
    "TokenUsage",
    "TurnRecord",
    "VotingSynthesizer",
    "available_providers",
    "build_from_dict",
    "build_middleware_stack",
    "build_quick",
    "build_synthesis_engine",
    "calculate_cost",
    "create_provider",
    "list_packs",
    "load_config",
    "load_pack",
]
