"""Decision 3.0 (vllm-sr/d3-mini) multimodal final match verifier."""

from __future__ import annotations

from typing import Any, Protocol

from bs4 import BeautifulSoup

from good_old_finder.models import (
    DecisionVerdict,
    GogFullDetails,
    ScoredCandidate,
    SteamFullDetails,
)

DEFAULT_DECISION_MODEL_ID = "vllm-sr/d3-mini"
DEFAULT_MIN_NOUL_PROBABILITY = 0.55
DEFAULT_MAX_DESCRIPTION_CHARS = 800
MAX_CONTEXT_IMAGES = 3


class DecisionVerifier(Protocol):
    """Protocol for an optional final decision verifier over top-K Steam candidates."""

    model_name: str

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        """Select at most one matching Steam App ID from `candidates`, or reject."""
        ...


def _clean_text(html: str, max_chars: int) -> str:
    if not html.strip():
        return ""
    text = BeautifulSoup(html, "html.parser").get_text(separator=" ", strip=True)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _steam_description_text(steam: SteamFullDetails, max_chars: int) -> str:
    raw = steam.short_description or steam.about_the_game or steam.detailed_description
    return _clean_text(raw, max_chars)


def _collect_images(gog: GogFullDetails, candidates: list[ScoredCandidate]) -> list[str]:
    urls: list[str] = []
    if gog.cover_url:
        urls.append(gog.cover_url)
    elif gog.screenshots:
        urls.append(gog.screenshots[0])

    for candidate in candidates:
        if len(urls) >= MAX_CONTEXT_IMAGES:
            break
        img = candidate.steam.header_image or (
            candidate.steam.screenshots[0] if candidate.steam.screenshots else None
        )
        if img and img not in urls:
            urls.append(img)
    return urls[:MAX_CONTEXT_IMAGES]


def build_d3_request(
    gog: GogFullDetails,
    candidates: list[ScoredCandidate],
    *,
    include_images: bool = True,
    max_description_chars: int = DEFAULT_MAX_DESCRIPTION_CHARS,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Build structured `state`, `questions`, and `images` for `model.system_one(...)`."""
    limited = candidates[:5]
    state: dict[str, Any] = {
        "gog_game": {
            "gog_id": gog.gog_id,
            "title": gog.title,
            "url": gog.url,
            "release_date": gog.release_date or gog.store_release_date,
            "developers": gog.developers,
            "publishers": gog.publishers,
            "genres": gog.genres,
            "tags": gog.tags[:10],
            "description": _clean_text(gog.description, max_description_chars),
        },
        "steam_candidates": [
            {
                "option_key": f"app_{cand.steam.appid}",
                "appid": cand.steam.appid,
                "name": cand.steam.name,
                "release_date": cand.steam.release_date,
                "developers": cand.steam.developers,
                "publishers": cand.steam.publishers,
                "genres": cand.steam.genres,
                "description": _steam_description_text(cand.steam, max_description_chars),
                "heuristic_combined_score": cand.decision.combined_score,
                "verifier_scores": {
                    k: v.score for k, v in cand.decision.verifier_scores.items() if v.available
                },
            }
            for cand in limited
        ],
    }

    choice_criteria: dict[str, str] = {
        "none": "None of the Steam candidates is the same video game as the GOG game.",
    }
    for cand in limited:
        key = f"app_{cand.steam.appid}"
        choice_criteria[key] = (
            f"Steam AppID {cand.steam.appid}: {cand.steam.name} "
            f"(heuristic score {cand.decision.combined_score:.2f})"
        )

    questions: dict[str, Any] = {
        "best_candidate": {
            "type": "choice",
            "instructions": (
                "Select the single Steam candidate that is the exact same video game as the "
                "GOG game, or 'none' if none of the candidates is the same game."
            ),
            "criteria": choice_criteria,
        },
        "is_match": {
            "type": "noul",
            "instructions": (
                "Is the best matching Steam candidate genuinely the same video game as the "
                "GOG game (not a sequel, DLC, soundtrack, demo, or unrelated game)?"
            ),
            "criteria": {
                "false": "No, none of the Steam candidates is the same game as the GOG game.",
                "true": "Yes, the selected Steam candidate is genuinely the same game.",
            },
        },
    }

    images = _collect_images(gog, limited) if include_images else []
    return state, questions, images


def parse_d3_response(
    result: dict[str, Any],
    candidates: list[ScoredCandidate],
    *,
    model_name: str,
    min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY,
) -> DecisionVerdict:
    """Parse `model.system_one(...)` output into a single-AppID `DecisionVerdict`."""
    answers = result.get("answers", {})
    if not isinstance(answers, dict):
        return DecisionVerdict(
            selected_appid=None,
            is_match=False,
            confidence=0.0,
            model_name=model_name,
            reason="decision model returned malformed answers payload",
        )

    best_ans = answers.get("best_candidate", {})
    noul_ans = answers.get("is_match", {})
    for label, ans in (("best_candidate", best_ans), ("is_match", noul_ans)):
        if isinstance(ans, dict) and "error" in ans:
            msg = ans.get("message") or ans.get("error")
            return DecisionVerdict(
                selected_appid=None,
                is_match=False,
                confidence=0.0,
                model_name=model_name,
                reason=f"decision model error on {label}: {msg}",
            )

    choice_key = best_ans.get("choice") if isinstance(best_ans, dict) else None
    probs = best_ans.get("probabilities", {}) if isinstance(best_ans, dict) else {}
    choice_prob = float(probs.get(choice_key, 0.0)) if isinstance(probs, dict) else 0.0
    noul_prob = float(noul_ans.get("noul", 0.0)) if isinstance(noul_ans, dict) else 0.0

    key_to_appid = {f"app_{cand.steam.appid}": cand.steam.appid for cand in candidates}
    selected_appid = key_to_appid.get(str(choice_key)) if choice_key else None

    accepted = selected_appid is not None and noul_prob >= min_noul_probability
    if accepted:
        confidence = round(max(0.0, min(1.0, min(choice_prob, noul_prob))), 4)
        return DecisionVerdict(
            selected_appid=selected_appid,
            is_match=True,
            confidence=confidence,
            model_name=model_name,
            reason=f"selected app_{selected_appid} (choice={choice_prob:.2f}, yes={noul_prob:.2f})",
        )

    reject_conf = round(max(0.0, min(1.0, 1.0 - noul_prob)), 4)
    return DecisionVerdict(
        selected_appid=None,
        is_match=False,
        confidence=reject_conf,
        model_name=model_name,
        reason=(
            f"rejected (choice={choice_key!r}, "
            f"yes={noul_prob:.2f} < {min_noul_probability:.2f})"
        ),
    )


class D3DecisionVerifier:
    """Lazy-loading HuggingFace Transformers verifier backed by `vllm-sr/d3-mini`."""

    def __init__(
        self,
        model_id: str = DEFAULT_DECISION_MODEL_ID,
        min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY,
        max_description_chars: int = DEFAULT_MAX_DESCRIPTION_CHARS,
        device: str | None = None,
        model: Any | None = None,
    ) -> None:
        self.model_name = model_id
        self.min_noul_probability = min_noul_probability
        self.max_description_chars = max_description_chars
        self.device = device
        self._model = model

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            from transformers import AutoModel
        except ImportError as exc:
            raise RuntimeError(
                "Decision model dependencies are not installed. "
                "Install them with: cd pipeline && uv sync --extra decision-model"
            ) from exc

        loaded = AutoModel.from_pretrained(self.model_name, trust_remote_code=True)
        if self.device is not None and hasattr(loaded, "to"):
            loaded = loaded.to(self.device)
        self._model = loaded
        return loaded

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        """Evaluate top-K Steam candidates in one `system_one` call and return a verdict."""
        if not candidates:
            return DecisionVerdict(
                selected_appid=None,
                is_match=False,
                confidence=1.0,
                model_name=self.model_name,
                reason="no candidates supplied",
            )

        model = self._load_model()
        state, questions, images = build_d3_request(
            gog,
            candidates,
            include_images=include_images,
            max_description_chars=self.max_description_chars,
        )
        try:
            result = model.system_one(
                state=state,
                questions=questions,
                images=images or None,
            )
        except Exception:
            if not images:
                raise
            # Retry text-only if a remote image URL fails to fetch or decode.
            result = model.system_one(state=state, questions=questions, images=None)

        return parse_d3_response(
            result,
            candidates,
            model_name=self.model_name,
            min_noul_probability=self.min_noul_probability,
        )
