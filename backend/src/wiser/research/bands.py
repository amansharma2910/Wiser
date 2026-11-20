"""The relevance band rule, and the URL arithmetic around it.

Pure functions, no I/O, because this is where the phase's least measured
numbers live and they need to be cheap to test. ADR 0009 chose bands relative
to the result set over absolute thresholds, on the grounds that Exa's score is
query dependent: a constant means one thing for a narrow query and something
else for a broad one, which is exactly when a constant stops working quietly.

ADR 0006 parameter 19 fixes the four values: accept at or above the best score
in the same query minus 0.10, reject below best minus 0.30 or below an
absolute floor of 0.30, escalate between.

**One reading of that parameter is recorded here rather than left implicit.**
Taken literally, a result set whose best score is 0.32 would accept that best
item, because 0.32 clears the 0.30 floor. MR-AC-3 says the opposite: "a bad
result set yields an empty topic, not its least bad member", and explains that
items "below the 0.30 floor or within noise of it" are not accepted. This
module implements the acceptance criterion: when the best score in a set does
not clear the floor by at least the accept margin, the whole set is treated as
noise and every candidate is rejected outright, without escalating any of them
to a paid judgement. Spending a model call to rank noise is the opposite of
what the cheap-by-design policy is for.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from wiser.models import Band

# Query parameters that identify a referrer or a campaign rather than a page.
# Stripping these and keeping everything else means two links to the same
# article deduplicate, while two genuinely different pages that differ only by
# an id parameter stay distinct.
TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "ref",
        "ref_src",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "source",
        "s",
    }
)


@dataclass(frozen=True)
class BandRule:
    accept_margin: float
    reject_margin: float
    floor: float

    @property
    def set_minimum(self) -> float:
        """The best score a set must reach before anything in it can be accepted."""
        return self.floor + self.accept_margin


@dataclass(frozen=True)
class BandedScore:
    band: Band
    score: float | None
    relative: float | None


def band_result_set(scores: list[float | None], rule: BandRule) -> list[BandedScore]:
    """Place every candidate in a set, judged against that set.

    A missing score is treated as a reject rather than as a zero: a result the
    vendor declined to score is not evidence of relevance, and the retrieval
    gate would be the only thing standing behind it.
    """
    present = [score for score in scores if score is not None]
    if not present:
        return [BandedScore(Band.REJECT, score, None) for score in scores]

    best = max(present)
    if best < rule.set_minimum:
        # The whole set is within noise of the floor. See the module docstring.
        return [BandedScore(Band.REJECT, score, _relative(score, best)) for score in scores]

    accept_at = best - rule.accept_margin
    reject_below = max(best - rule.reject_margin, rule.floor)

    banded: list[BandedScore] = []
    for score in scores:
        if score is None:
            banded.append(BandedScore(Band.REJECT, None, None))
        elif score >= accept_at:
            banded.append(BandedScore(Band.ACCEPT, score, _relative(score, best)))
        elif score < reject_below:
            banded.append(BandedScore(Band.REJECT, score, _relative(score, best)))
        else:
            banded.append(BandedScore(Band.ESCALATE, score, _relative(score, best)))
    return banded


def _relative(score: float | None, best: float) -> float | None:
    """The score expressed against the best in its own set.

    A difference rather than a ratio, because the margins are differences.
    The tracking plan records this and never the raw score, so that nothing
    invites averaging a number across queries that do not share a scale.
    """
    if score is None:
        return None
    return round(score - best, 4)


def canonical_url(url: str) -> str:
    """A dedup key for a page, not a URL to fetch.

    Scheme and host are lowercased, a leading www is dropped, a trailing
    slash is dropped, the fragment goes, tracking parameters go, and whatever
    query remains is sorted so parameter order cannot create a second key.
    """
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/") or "/"
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
    )
    return urlunsplit((parts.scheme.lower() or "https", host, path, urlencode(query), ""))


def domain_of(url: str) -> str:
    """The registrable-ish host, used for the per-course domain cap.

    Deliberately not a public suffix lookup: that would be a dependency for a
    cap of two items, and a subdomain counting separately is a smaller error
    than a new library.
    """
    host = urlsplit(url.strip()).netloc.lower()
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    host = host.split(":")[0]
    return host[4:] if host.startswith("www.") else host


def truncate_extract(text: str, *, limit: int) -> tuple[str, bool]:
    """Cap an extract, reporting whether anything was cut.

    The edge case is explicit that Phase 3 has to know it is working from a
    partial source, so the flag travels with the row rather than being
    inferred from the length.
    """
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned, False
    return cleaned[:limit], True
