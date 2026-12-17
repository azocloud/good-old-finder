"""Google Gemini Decisions API (`gemini-decision-2`, `gemini-decision-1`) verifier."""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Callable
from io import BytesIO
from typing import Any

import httpx
from PIL import Image, UnidentifiedImageError

from good_old_finder.matchers.decision_model import (
    DEFAULT_MAX_DESCRIPTION_CHARS,
    DEFAULT_MIN_NOUL_PROBABILITY,
    _clean_text,
    _collect_labeled_images,
    _steam_description_text,
)
from good_old_finder.matchers.decision_rate_limiter import (
    DecisionQuotaExhaustedError,
    DecisionRateLimiter,
)
from good_old_finder.models import (
    DecisionVerdict,
    GogFullDetails,
    ScoredCandidate,
)
from good_old_finder.rate_limiter import PoliteHttpClient

DEFAULT_GEMINI_MODEL_ID = "gemini-decision-2"
DEFAULT_GEMINI_RPM = 200
DEFAULT_GEMINI_TPM = 50_000
DEFAULT_GEMINI_RPD = 10_000
GEMINI_API_VERSION = "v1beta"
GEMINI_API_KEY_ENV_VARS: tuple[str, ...] = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
GEMINI_IMAGE_RESOLUTION = "low"
MAX_INLINE_IMAGE_BYTES = 15 * 1024 * 1024

_PILLOW_FORMAT_TO_MIME: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
}
_SAFETY_ERROR_CODES = frozenset(
    {"safety", "prohibited_content", "blocklist", "image_safety", "content_blocked"}
)
_FATAL_HTTP_CODES = frozenset({401, 403, 404})
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})

ImageFetcher = Callable[[str], bytes | None]


def resolve_gemini_api_key(explicit_api_key: str | None = None) -> str:
    """Resolve Gemini API key from explicit value or environment variables."""
    if explicit_api_key and explicit_api_key.strip():
        return explicit_api_key.strip()
    for env_var in GEMINI_API_KEY_ENV_VARS:
        val = os.environ.get(env_var, "").strip()
        if val:
            return val
    raise RuntimeError(
        "Gemini API key not found. Set the GEMINI_API_KEY (or GOOGLE_API_KEY) "
        "environment variable, or pass --decision-api-key."
    )


def _fetch_image_bytes(
    url: str,
    http: PoliteHttpClient | None,
    fetcher: ImageFetcher | None,
) -> bytes | None:
    if fetcher is not None:
        return fetcher(url)
    try:
        if http is not None:
            return http.get(url).content
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.content
    except (httpx.HTTPError, ValueError):
        return None


def _encode_inline_image(raw: bytes) -> tuple[str, str] | None:
    """Validate/normalize image bytes via Pillow and return (base64_str, mime_type)."""
    if not raw or len(raw) > MAX_INLINE_IMAGE_BYTES:
        return None
    try:
        with Image.open(BytesIO(raw)) as img:
            fmt = (img.format or "").upper()
            mime = _PILLOW_FORMAT_TO_MIME.get(fmt)
            if mime is not None:
                return base64.b64encode(raw).decode("ascii"), mime
            out = BytesIO()
            img.convert("RGB").save(out, format="JPEG", quality=85)
            encoded = out.getvalue()
            if len(encoded) > MAX_INLINE_IMAGE_BYTES:
                return None
            return base64.b64encode(encoded).decode("ascii"), "image/jpeg"
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def _build_base_state_and_criteria(
    gog: GogFullDetails,
    candidates: list[ScoredCandidate],
    max_description_chars: int,
) -> tuple[dict[str, Any], dict[str, str], list[ScoredCandidate]]:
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
    return state, choice_criteria, limited


def build_gemini_request(
    gog: GogFullDetails,
    candidates: list[ScoredCandidate],
    *,
    include_images: bool = True,
    max_description_chars: int = DEFAULT_MAX_DESCRIPTION_CHARS,
    image_resolution: str = GEMINI_IMAGE_RESOLUTION,
    http: PoliteHttpClient | None = None,
    image_fetcher: ImageFetcher | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Build `input` content blocks and `questions` for Gemini `client.decisions.create`."""
    state, choice_criteria, limited = _build_base_state_and_criteria(
        gog, candidates, max_description_chars
    )

    loaded_images: list[tuple[dict[str, Any], str, str]] = []
    if include_images:
        urls, raw_meta = _collect_labeled_images(gog, limited)
        for url, meta in zip(urls, raw_meta, strict=True):
            raw_bytes = _fetch_image_bytes(url, http=http, fetcher=image_fetcher)
            if not raw_bytes:
                continue
            encoded = _encode_inline_image(raw_bytes)
            if encoded is None:
                continue
            b64_data, mime_type = encoded
            numbered_meta = dict(meta)
            numbered_meta["image_number"] = len(loaded_images) + 1
            loaded_images.append((numbered_meta, b64_data, mime_type))

    if loaded_images:
        state["attached_images"] = [meta for meta, _, _ in loaded_images]

    input_blocks: list[dict[str, Any]] = [
        {"type": "text", "text": json.dumps(state, ensure_ascii=False) + "\n"}
    ]
    for meta, b64_data, mime_type in loaded_images:
        if meta.get("entity") == "gog_game":
            label = f"Image {meta['image_number']} (gog_game: {meta.get('title', '')})"
        else:
            label = (
                f"Image {meta['image_number']} "
                f"(steam_candidate {meta.get('option_key', '')}: {meta.get('name', '')})"
            )
        input_blocks.append({"type": "text", "text": f"\n{label}:\n"})
        input_blocks.append(
            {
                "type": "image",
                "data": b64_data,
                "mime_type": mime_type,
                "resolution": image_resolution,
            }
        )

    questions: dict[str, Any] = {
        "best_candidate": {
            "type": "choice",
            "instructions": (
                "Select the single Steam candidate that is the same video game as the GOG game, "
                "or 'none' if none of the candidates is the same game. "
                "Full-game editions or bundles on GOG (such as Deluxe, Digital Deluxe, Complete, "
                "Ultimate, GOTY, Gold, Platinum, Definitive, Enhanced, or Anthology editions "
                "that include the base game) SHOULD match the corresponding base game's Steam "
                "AppID, because Steam sells those editions as store bundles on the base game "
                "page rather than separate AppIDs. Standalone DLCs, supporter/upgrade packs, "
                "skin/item packs, demos, soundtracks, artbooks, and sequels MUST be rejected "
                "('none'). When `attached_images` are provided, use them to compare "
                "cover/header/screenshot artwork carefully even when aspect ratios or screenshot "
                "orders differ."
            ),
            "criteria": choice_criteria,
        },
        "is_match": {
            "type": "noul",
            "instructions": (
                "Is the best matching Steam candidate genuinely the same video game as the GOG "
                "game? Full-game editions or bundles on GOG (Deluxe, Digital Deluxe, Complete, "
                "Ultimate, GOTY, Gold, Platinum, Definitive, Enhanced, Anthology) count as a "
                "match to the Steam base game AppID, whereas standalone DLCs, upgrade/skin/item "
                "packs, demos, soundtracks, artbooks, sequels, or unrelated games do NOT. "
                "When `attached_images` are provided, verify visual artwork consistency "
                "even across different aspect ratios or screenshot orders."
            ),
            "criteria": {
                "true_description": (
                    "Yes, the selected Steam candidate is genuinely the same video game."
                ),
                "false_description": (
                    "No, none of the Steam candidates is the same video game as the GOG game."
                ),
            },
        },
    }
    return input_blocks, questions, len(loaded_images)


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _extract_total_tokens(result: Any) -> int | None:
    usage = _field(result, "usage")
    if usage is None:
        return None
    total = _field(usage, "total_tokens")
    if total is None:
        total = _field(usage, "total_input_tokens")
    if total is None:
        return None
    try:
        return max(0, int(total))
    except (TypeError, ValueError):
        return None


def parse_gemini_response(
    result: Any,
    candidates: list[ScoredCandidate],
    *,
    model_name: str,
    min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY,
    images_sent: int = 0,
    text_only_fallback: bool = False,
) -> tuple[DecisionVerdict, int | None]:
    """Parse Gemini `CreateDecisionResponse` (SDK object or dict) into a `DecisionVerdict`."""
    total_tokens = _extract_total_tokens(result)
    answers = _field(result, "answers")
    if not isinstance(answers, dict):
        return (
            DecisionVerdict(
                selected_appid=None,
                is_match=False,
                confidence=0.0,
                model_name=model_name,
                reason="decision model returned malformed answers payload",
                images_sent=images_sent,
                text_only_fallback=text_only_fallback,
            ),
            total_tokens,
        )

    best_ans = answers.get("best_candidate")
    noul_ans = answers.get("is_match")
    for label, ans in (("best_candidate", best_ans), ("is_match", noul_ans)):
        err = _field(ans, "error")
        if err:
            msg = _field(ans, "message") or err
            return (
                DecisionVerdict(
                    selected_appid=None,
                    is_match=False,
                    confidence=0.0,
                    model_name=model_name,
                    reason=f"decision model error on {label}: {msg}",
                    images_sent=images_sent,
                    text_only_fallback=text_only_fallback,
                ),
                total_tokens,
            )

    choice_key = _field(best_ans, "choice")
    choice_key_str = str(choice_key) if choice_key else None
    raw_probs = _field(best_ans, "probabilities")
    choice_probabilities = (
        {str(k): round(float(v), 4) for k, v in raw_probs.items()}
        if isinstance(raw_probs, dict)
        else {}
    )
    raw_choice_prob = (
        raw_probs.get(choice_key_str)
        if isinstance(raw_probs, dict) and choice_key_str is not None
        else None
    )
    if raw_choice_prob is None:
        raw_choice_prob = _field(best_ans, "confidence", 0.0)
    choice_prob = float(raw_choice_prob or 0.0)

    noul_prob = float(_field(noul_ans, "noul", 0.0) or 0.0)
    clamped_noul = round(max(0.0, min(1.0, noul_prob)), 4)

    key_to_appid = {f"app_{cand.steam.appid}": cand.steam.appid for cand in candidates}
    selected_appid = key_to_appid.get(choice_key_str) if choice_key_str else None

    accepted = selected_appid is not None and noul_prob >= min_noul_probability
    if accepted:
        confidence = round(max(0.0, min(1.0, min(choice_prob, noul_prob))), 4)
        return (
            DecisionVerdict(
                selected_appid=selected_appid,
                candidate_appid=selected_appid,
                is_match=True,
                confidence=confidence,
                noul_probability=clamped_noul,
                model_name=model_name,
                reason=(
                    f"selected app_{selected_appid} "
                    f"(choice={choice_prob:.2f}, yes={noul_prob:.2f})"
                ),
                choice_key=choice_key_str,
                choice_probabilities=choice_probabilities,
                images_sent=images_sent,
                text_only_fallback=text_only_fallback,
            ),
            total_tokens,
        )

    reject_conf = round(max(0.0, min(1.0, 1.0 - noul_prob)), 4)
    return (
        DecisionVerdict(
            selected_appid=None,
            candidate_appid=selected_appid,
            is_match=False,
            confidence=reject_conf,
            noul_probability=clamped_noul,
            model_name=model_name,
            reason=(
                f"rejected (choice={choice_key!r}, "
                f"yes={noul_prob:.2f} < {min_noul_probability:.2f})"
            ),
            choice_key=choice_key_str,
            choice_probabilities=choice_probabilities,
            images_sent=images_sent,
            text_only_fallback=text_only_fallback,
        ),
        total_tokens,
    )


def _extract_error_info(exc: Exception) -> tuple[int | None, str | None]:
    code = getattr(exc, "code", None)
    status_code = int(code) if isinstance(code, int) else None
    err_code: str | None = None
    response_json = getattr(exc, "response_json", None) or getattr(exc, "details", None)
    if isinstance(response_json, dict):
        err_obj = response_json.get("error")
        if isinstance(err_obj, dict) and isinstance(err_obj.get("code"), str):
            err_code = err_obj["code"].lower()
    if err_code is None:
        status_attr = getattr(exc, "status", None)
        if isinstance(status_attr, str) and status_attr.lower() in _SAFETY_ERROR_CODES:
            err_code = status_attr.lower()
    if err_code is None:
        lower_msg = str(exc).lower()
        for candidate_code in _SAFETY_ERROR_CODES:
            if candidate_code in lower_msg:
                err_code = candidate_code
                break
    return status_code, err_code


def _is_retryable_error(exc: Exception, status_code: int | None) -> bool:
    if status_code in _RETRYABLE_HTTP_CODES:
        return True
    return isinstance(exc, (httpx.TransportError, TimeoutError, ConnectionError))


class GeminiDecisionVerifier:
    """Google Gemini Decisions API verifier (`gemini-decision-2` / `gemini-decision-1`)."""

    def __init__(
        self,
        model_id: str = DEFAULT_GEMINI_MODEL_ID,
        *,
        min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY,
        max_description_chars: int = DEFAULT_MAX_DESCRIPTION_CHARS,
        api_key: str | None = None,
        rpm: int | None = DEFAULT_GEMINI_RPM,
        tpm: int | None = DEFAULT_GEMINI_TPM,
        rpd: int | None = DEFAULT_GEMINI_RPD,
        image_resolution: str = GEMINI_IMAGE_RESOLUTION,
        max_retries: int = 3,
        base_backoff: float = 2.0,
        max_backoff: float = 60.0,
        http: PoliteHttpClient | None = None,
        image_fetcher: ImageFetcher | None = None,
        client: Any | None = None,
        rate_limiter: DecisionRateLimiter | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        self.model_id = model_id
        self.model_name = f"gemini/{model_id}"
        self.min_noul_probability = min_noul_probability
        self.max_description_chars = max_description_chars
        self._api_key = api_key
        self._image_resolution = image_resolution
        self._max_retries = max_retries
        self._base_backoff = base_backoff
        self._max_backoff = max_backoff
        self._http = http
        self._image_fetcher = image_fetcher
        self._client = client
        self._sleep = sleep_fn
        self._on_status = on_status
        self.rate_limiter = rate_limiter or DecisionRateLimiter(
            rpm=rpm,
            tpm=tpm,
            rpd=rpd,
            model_name=self.model_name,
            sleep_fn=sleep_fn,
            on_wait=on_status,
        )

    def _emit(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = resolve_gemini_api_key(self._api_key)
        try:
            from google import genai
        except ImportError as exc:
            raise RuntimeError(
                "Google GenAI SDK (`google-genai>=3.2.0`) is not installed. "
                "Install pipeline dependencies with: cd pipeline && uv sync"
            ) from exc

        client = genai.Client(
            api_key=api_key,
            http_options={"api_version": GEMINI_API_VERSION},
        )
        decisions_ns = getattr(client, "decisions", None)
        if decisions_ns is None or not callable(getattr(decisions_ns, "create", None)):
            raise RuntimeError(
                "Installed `google-genai` version does not support `client.decisions.create`. "
                "Upgrade to `google-genai>=3.2.0`."
            )
        self._client = client
        limits_desc = (
            f"rpm={self.rate_limiter.rpm or 'off'}, "
            f"tpm={self.rate_limiter.tpm or 'off'}, "
            f"rpd={self.rate_limiter.rpd or 'off'}"
        )
        self._emit(f"Initialized Gemini Decisions API client for {self.model_name} ({limits_desc})")
        return client

    def _invoke_with_retries(
        self,
        client: Any,
        input_blocks: list[dict[str, Any]],
        questions: dict[str, Any],
    ) -> Any:
        for attempt in range(self._max_retries + 1):
            self.rate_limiter.acquire()
            try:
                result = client.decisions.create(
                    model=self.model_id,
                    input=input_blocks,
                    questions=questions,
                )
            except DecisionQuotaExhaustedError:
                raise
            except Exception as exc:
                status_code, _ = _extract_error_info(exc)
                if not _is_retryable_error(exc, status_code) or attempt >= self._max_retries:
                    raise
                delay = min(self._max_backoff, self._base_backoff * (2**attempt))
                code_label = f"HTTP {status_code}" if status_code else type(exc).__name__
                self._emit(
                    f"Gemini Decisions API returned {code_label}; "
                    f"retrying in {delay:.1f}s ({attempt + 1}/{self._max_retries})"
                )
                self._sleep(delay)
                continue

            self.rate_limiter.record_tokens(_extract_total_tokens(result))
            return result
        raise RuntimeError("Gemini Decisions API retries exhausted unexpectedly")

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        """Evaluate top-K Steam candidates in one Gemini Decisions API call."""
        if not candidates:
            return DecisionVerdict(
                selected_appid=None,
                is_match=False,
                confidence=1.0,
                model_name=self.model_name,
                reason="no candidates supplied",
            )

        client = self._get_client()
        input_blocks, questions, images_sent = build_gemini_request(
            gog,
            candidates,
            include_images=include_images,
            max_description_chars=self.max_description_chars,
            image_resolution=self._image_resolution,
            http=self._http,
            image_fetcher=self._image_fetcher,
        )

        fell_back_to_text = False
        try:
            result = self._invoke_with_retries(client, input_blocks, questions)
        except (DecisionQuotaExhaustedError, ImportError):
            raise
        except Exception as exc:
            status_code, err_code = _extract_error_info(exc)
            if status_code in _FATAL_HTTP_CODES or _is_retryable_error(exc, status_code):
                raise
            if images_sent > 0:
                self._emit(
                    f"Image context failed for GOG {gog.gog_id} ({type(exc).__name__}: {exc}); "
                    f"retrying {self.model_name} text-only"
                )
                fell_back_to_text = True
                text_blocks, text_questions, _ = build_gemini_request(
                    gog,
                    candidates,
                    include_images=False,
                    max_description_chars=self.max_description_chars,
                )
                try:
                    result = self._invoke_with_retries(client, text_blocks, text_questions)
                except (DecisionQuotaExhaustedError, ImportError):
                    raise
                except Exception as text_exc:
                    _, text_err_code = _extract_error_info(text_exc)
                    if text_err_code in _SAFETY_ERROR_CODES:
                        return DecisionVerdict(
                            selected_appid=None,
                            is_match=False,
                            confidence=0.0,
                            model_name=self.model_name,
                            reason=f"decision model safety block ({text_err_code}): {text_exc}",
                            images_sent=images_sent,
                            text_only_fallback=True,
                        )
                    raise
            elif err_code in _SAFETY_ERROR_CODES:
                return DecisionVerdict(
                    selected_appid=None,
                    is_match=False,
                    confidence=0.0,
                    model_name=self.model_name,
                    reason=f"decision model safety block ({err_code}): {exc}",
                    images_sent=0,
                    text_only_fallback=False,
                )
            else:
                raise

        verdict, _ = parse_gemini_response(
            result,
            candidates,
            model_name=self.model_name,
            min_noul_probability=self.min_noul_probability,
            images_sent=images_sent,
            text_only_fallback=fell_back_to_text,
        )
        return verdict
