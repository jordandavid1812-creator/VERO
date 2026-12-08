"""Request/response models. Inputs forbid unknown fields and bound every length."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from vero.security.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH

Username = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$"
    ),
]
ModelId = Annotated[
    str,
    StringConstraints(min_length=3, max_length=200, pattern=r"^[a-z0-9_-]+:[A-Za-z0-9._:/@-]+$"),
]
ToolName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
ObjId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
ThinkingMode = Literal["auto", "quick", "think", "deep"]


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# -- auth -------------------------------------------------------------------------------
class SetupIn(In):
    username: Username
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    setup_token: str = Field(min_length=1, max_length=256)


class LoginIn(In):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


OtpCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=32)]


class UserOut(BaseModel):
    id: str
    username: str
    role: str


class LoginOut(BaseModel):
    """Either a signed-in user, or a pending second-factor challenge."""

    user: UserOut | None
    mfa_required: bool = False
    mfa_token: str | None = None


class MfaLoginIn(In):
    mfa_token: str = Field(min_length=10, max_length=128)
    code: OtpCode


class RegisterIn(In):
    invite_code: str = Field(min_length=10, max_length=128)
    username: Username
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


# -- account --------------------------------------------------------------------------
class AccountOut(BaseModel):
    id: str
    username: str
    role: str
    created_at: datetime
    totp_enabled: bool
    recovery_codes_left: int


class PasswordChangeIn(In):
    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class ReauthIn(In):
    """Re-authentication for sensitive actions: password, plus a 2FA code if enabled."""

    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    code: OtpCode | None = None


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class TotpEnableIn(In):
    code: OtpCode


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class AccountDeleteIn(ReauthIn):
    confirm: Literal["DELETE"]


class ExportOut(BaseModel):
    format: str
    version: int
    exported_at: datetime
    user: dict[str, Any]
    presets: list[dict[str, Any]]
    conversations: list[dict[str, Any]]
    knowledge_bases: list[dict[str, Any]] = []
    documents: list[dict[str, Any]] = []
    memories: list[dict[str, Any]] = []
    audit_log: list[dict[str, Any]]


# -- admin --------------------------------------------------------------------------------
class AdminUserOut(BaseModel):
    id: str
    username: str
    role: str
    created_at: datetime
    totp_enabled: bool


class RolePatch(In):
    role: Literal["admin", "user"]


class InviteIn(In):
    role: Literal["admin", "user"] = "user"
    expires_hours: int | None = Field(default=None, ge=1, le=24 * 30)


class InviteOut(BaseModel):
    id: str
    role: str
    created_by: str | None
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None
    status: Literal["pending", "used", "expired"]


class InviteCreatedOut(InviteOut):
    code: str  # shown once; only its hash is stored


class AuthStatusOut(BaseModel):
    setup_required: bool
    user: UserOut | None


class CsrfOut(BaseModel):
    csrf_token: str


# -- models -----------------------------------------------------------------------------
class ModelOut(BaseModel):
    id: str
    provider: str
    label: str


class ModelsOut(BaseModel):
    models: list[ModelOut]
    default: str | None
    # Local models (usable for Private chats) and the one a new private chat gets.
    local: list[str] = []
    private_model: str | None = None


# -- presets ------------------------------------------------------------------------------
class PresetIn(In):
    name: str = Field(min_length=1, max_length=100)
    system_prompt: str = Field(default="", max_length=20_000)
    model: ModelId | None = None
    tools: list[ToolName] = Field(default_factory=list, max_length=50)
    knowledge: list[ObjId] = Field(default_factory=list, max_length=50)
    mode: ThinkingMode | None = None


class PresetPatch(In):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    system_prompt: str | None = Field(default=None, max_length=20_000)
    model: ModelId | None = None
    tools: list[ToolName] | None = Field(default=None, max_length=50)
    knowledge: list[ObjId] | None = Field(default=None, max_length=50)
    mode: ThinkingMode | None = None


class PresetOut(BaseModel):
    id: str
    name: str
    system_prompt: str
    model: str | None
    tools: list[str]
    knowledge: list[str]
    mode: str | None = None
    updated_at: datetime


# -- chats --------------------------------------------------------------------------------
class ChatCreate(In):
    model: ModelId | None = None
    preset_id: ObjId | None = None
    temporary: bool = False
    private: bool = False
    mode: ThinkingMode | None = None


class ChatPatch(In):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    model: ModelId | None = None
    preset_id: ObjId | None = None
    mode: ThinkingMode | None = None
    trust_code: bool | None = None


class ChatOut(BaseModel):
    id: str
    title: str
    model: str
    mode: str = "think"
    preset_id: str | None
    total_cost_usd: float
    created_at: datetime
    updated_at: datetime
    temporary: bool = False
    private: bool = False
    expires_at: datetime | None = None
    forked_from: str | None = None
    trust_code: bool = False


class MessageOut(BaseModel):
    id: int
    seq: int
    parent_id: int | None = None
    # All versions of this message (itself included), oldest first; more than one
    # means it was edited or retried.
    sibling_ids: list[int] = []
    role: str
    content: str
    model: str | None
    status: str
    cost_usd: float | None
    tool_steps: list[dict[str, Any]] = []
    attachments: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    mode: str | None = None
    reasoning: str | None = None
    check: dict[str, Any] | None = None
    route: str | None = None
    created_at: datetime


class ChatDetailOut(ChatOut):
    # The branch being shown, first message to last.
    messages: list[MessageOut]
    # Compaction: what the model sees instead of the messages up to summary_upto_id.
    summary: str | None = None
    summary_upto_id: int | None = None
    forked_from_title: str | None = None


class SendIn(In):
    content: str = Field(min_length=1)
    model: ModelId | None = None
    # Files already uploaded to this chat (POST /api/chats/{id}/attachments).
    attachments: list[ObjId] = Field(default_factory=list, max_length=10)
    # Start a new version: the reply this message follows (null: the very start).
    # Leave it out to continue the branch being shown.
    parent_id: int | None = Field(default=None, ge=1)
    # The artifact the user has open and is asking about (its id is passed to the model).
    artifact_id: ObjId | None = None
    # Deep Research: answer with a researched report instead of a normal reply.
    research: bool = False


class RetryIn(In):
    model: ModelId | None = None


class BranchIn(In):
    message_id: int = Field(ge=1)


class ForkIn(In):
    # Copy up to and including this message; leave it out for the branch being shown.
    message_id: int | None = Field(default=None, ge=1)


class CompactOut(BaseModel):
    summary: str
    summary_upto_id: int
    total_cost_usd: float


class SearchHitOut(BaseModel):
    conversation_id: str
    title: str
    message_id: int | None
    snippet: str


# -- tools and approvals ------------------------------------------------------------
ToolPattern = Annotated[str, StringConstraints(pattern=r"^[a-z*][a-z0-9_*]{0,63}$")]
Domain = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=253,
        pattern=r"^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$",
    ),
]


class ApprovalIn(In):
    decision: Literal["allow", "deny"]
    # "Always allow" this tool (for web_fetch: this domain) from now on.
    remember: bool = False


class ToolInfoOut(BaseModel):
    name: str
    description: str
    risk: str


class RuleIn(In):
    effect: Literal["allow", "deny", "ask"]
    tool: ToolPattern
    domain: Domain | None = None


class RuleOut(BaseModel):
    id: str
    effect: str
    tool: str
    domain: str | None
    created_at: datetime


class ToolSettingsOut(BaseModel):
    mode: str
    tools: list[ToolInfoOut]
    rules: list[RuleOut]
    subagents: list[str]
    # False while the owner keeps the mode below Trusted: allow rules are then ignored.
    allow_rules: bool = True


class ModeIn(In):
    mode: Literal["read_only", "ask", "trusted"]


# -- knowledge ---------------------------------------------------------------------
class KnowledgeBaseIn(In):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)


class KnowledgeBasePatch(In):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class KnowledgeBaseOut(BaseModel):
    id: str
    name: str
    description: str
    created_at: datetime
    documents: int


class DocumentOut(BaseModel):
    id: str
    name: str
    kind: str
    size_bytes: int
    status: str
    error: str | None
    chars: int
    pages: int | None
    knowledge_base_id: str | None
    conversation_id: str | None
    created_at: datetime


class ChunkOut(BaseModel):
    chunk_id: int
    document_id: str
    document_name: str
    page: int | None
    text: str


class StorageOut(BaseModel):
    used_bytes: int
    quota_bytes: int
    upload_max_bytes: int
    accepted: list[str]
    vector_search: bool
    # Scanned PDFs and images of documents can be read (OCR).
    ocr: bool = False


class UploadStartIn(In):
    name: str = Field(min_length=1, max_length=1000)
    size: int = Field(ge=1)
    knowledge_base_id: ObjId | None = None
    conversation_id: ObjId | None = None


class UploadStartOut(BaseModel):
    id: str
    chunk_bytes: int


class UploadProgressOut(BaseModel):
    received: int
    size: int


# -- memory (M4) ------------------------------------------------------------------------
class MemoryIn(In):
    content: str = Field(min_length=1, max_length=600)


class MemoryApproveIn(In):
    # Optional edited text; omitted means "save as suggested".
    content: str | None = Field(default=None, min_length=1, max_length=600)


class MemorySettingsIn(In):
    enabled: bool


class MemoryOut(BaseModel):
    id: str
    content: str
    status: Literal["pending", "active"]
    source: Literal["user", "assistant"]
    flagged: bool
    conversation_id: str | None
    created_at: datetime
    updated_at: datetime


class MemoryListOut(BaseModel):
    # available: the server offers memory at all (VERO_ENABLE_MEMORY).
    available: bool
    enabled: bool
    max_items: int
    items: list[MemoryOut]


# -- extensibility (M6) ------------------------------------------------------------------
SkillName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]


class SkillIn(In):
    name: SkillName
    description: str = Field(min_length=1, max_length=300)
    instructions: str = Field(min_length=1, max_length=20_000)


class SkillPatchIn(In):
    name: SkillName | None = None
    description: str | None = Field(default=None, min_length=1, max_length=300)
    instructions: str | None = Field(default=None, min_length=1, max_length=20_000)
    enabled: bool | None = None


class SkillToggleIn(In):
    enabled: bool


class SkillOut(BaseModel):
    id: str | None
    name: str
    description: str
    instructions: str
    enabled: bool
    # mine: the user's own (editable); server: shared by the server operator (read-only);
    # connection: a prompt offered by an MCP connection (approved by the owner)
    source: Literal["mine", "server", "connection"]
    updated_at: datetime | None
    connection: str | None = None
    arguments: list[dict[str, Any]] = []


class SkillListOut(BaseModel):
    available: bool
    max_items: int
    items: list[SkillOut]


class McpApprovalIn(In):
    server: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    tool: str = Field(min_length=1, max_length=128)
    approve: bool


class McpToolOut(BaseModel):
    name: str
    tool: str
    kind: Literal["tool", "prompt"] = "tool"
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None
    risk: str
    state: Literal["approved", "new", "changed"]


class McpSamplingOut(BaseModel):
    mode: Literal["ask", "auto"]
    per_hour: int
    max_tokens: int
    max_usd_per_day: float
    used_this_hour: int
    spent_today: float


class McpServerOut(BaseModel):
    name: str
    transport: Literal["program", "remote"]
    enabled: bool
    status: Literal["off", "connecting", "sign_in", "ready", "error"]
    error: str | None
    users: Literal["owners", "all"]
    risk: str
    auth: Literal["none", "oauth"]
    signed_in: bool
    sign_in_url: str | None
    sandboxed: bool
    sampling: McpSamplingOut | None = None
    tools: list[McpToolOut]
    skipped: list[str]


class McpOverviewOut(BaseModel):
    config_path: str
    error: str | None
    servers: list[McpServerOut]


class HooksOut(BaseModel):
    path: str
    error: str | None
    loaded: bool
    rules: dict[str, list[dict[str, Any]]]


# -- layered settings (M7) ---------------------------------------------------------------------
class PrefOut(BaseModel):
    key: str
    label: str
    group: str
    help: str
    kind: str
    choices: list[Any]
    ordered: bool
    personal: bool
    low: int
    high: int
    default: Any
    value: Any
    # default | server | workspace | you
    source: str
    locked_by: Literal["server", "workspace"] | None
    max: Any
    max_by: Literal["server", "workspace"] | None
    mine: bool


class WorkspacePrefOut(BaseModel):
    value: Any
    has_value: bool
    locked: bool
    max: Any


class ServerPrefsOut(BaseModel):
    """The owner's view: the server file's state and the workspace layer."""

    path: str
    error: str | None
    defaults: dict[str, Any]
    locked: dict[str, Any]
    max: dict[str, Any]
    workspace: dict[str, WorkspacePrefOut]


class ShortcutActionOut(BaseModel):
    action: str
    label: str
    default: str


class PrefsOut(BaseModel):
    items: list[PrefOut]
    shortcut_actions: list[ShortcutActionOut]
    server: ServerPrefsOut | None


class PrefValueIn(In):
    value: Any = None


class WorkspacePrefIn(In):
    value: Any = None
    # False: no default from the workspace (lower layers decide).
    has_value: bool = True
    locked: bool = False
    max: Any = None


# -- share links (M7) ------------------------------------------------------------------------
class ShareIn(In):
    days: int | None = Field(default=None, ge=1, le=365)


class ShareOut(BaseModel):
    id: str
    conversation_id: str
    title: str
    scope: Literal["members", "public"]
    created_at: datetime
    expires_at: datetime
    revoked: bool
    views: int
    owner: str | None = None  # username, in the owner's list of all links
    url: str | None = None  # only right after creation (the secret isn't stored)


class SharedMessageOut(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime | None
    attachments: list[str] = []


class SharedChatOut(BaseModel):
    title: str
    shared_by: str
    created_at: datetime
    expires_at: datetime
    messages: list[SharedMessageOut]
