"""Decision pipeline: auth, rule, map, correspondent, model. The first stage to answer wins."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .headers import Headers, auth_failed
from .providers import Provider, build_input
from .rules import RuleSet
from .tree import Tree

KEEP = "INBOX"


@dataclass
class Decision:
    stage: str
    target: str
    score: float | None = None

    @property
    def is_keep(self) -> bool:
        return self.target == KEEP


@dataclass
class Context:
    tree: Tree
    rules: RuleSet
    correspondents: set[str]
    aliases: set[str]
    refile_map: dict[str, str]
    keep_days: int
    min_confidence: float
    provider: Provider


def _people_target(h: Headers, ctx: Context, now: datetime) -> str:
    date = h.date
    if date is None:
        return KEEP
    if date.tzinfo is None:
        date = date.replace(tzinfo=UTC)
    if now - date <= timedelta(days=ctx.keep_days):
        return KEEP
    if any(a.endswith("@eccg.coop") for a in [h.from_addr, *h.to, *h.cc]):
        return "ECCG.People"
    return "Personal.People"


async def decide(
    h: Headers,
    subject: str,
    body: str,
    ctx: Context,
    *,
    mode: str,
    source_folder: str = "INBOX",
    now: datetime | None = None,
) -> Decision:
    if auth_failed(h):
        return Decision("auth", KEEP)
    if target := ctx.rules.match(h):
        return Decision("rule", target)
    if mode == "refile" and (mapped := ctx.refile_map.get(source_folder, "classify")) != "classify":
        return Decision("map", mapped)
    if h.from_addr in ctx.correspondents and h.from_addr not in ctx.aliases:
        if mode == "refile":
            return Decision("correspondent", _people_target(h, ctx, now or datetime.now(UTC)))
        return Decision("correspondent", KEEP)
    result = await ctx.provider.classify(build_input(h, subject, body), ctx.tree.descriptions)
    filed = result.predicted_folder in ctx.tree.leaves and result.confidence >= ctx.min_confidence
    return Decision("model", result.predicted_folder if filed else KEEP, result.confidence)
