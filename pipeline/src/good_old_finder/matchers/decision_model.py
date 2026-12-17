"""Decision 3.0 (vllm-sr/d3-mini) multimodal final match verifier."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from bs4 import BeautifulSoup

from good_old_finder.models import (
    DecisionVerdict,
    GogFullDetails,
    ScoredCandidate,
    SteamFullDetails,
)

DEFAULT_DECISION_MODEL_ID = "vllm-sr/d3-mini"
DEFAULT_MIN_NOUL_PROBABILITY = 0.55
DEFAULT_POTENTIAL_MIN_NOUL_PROBABILITY = 0.35
DEFAULT_MAX_DESCRIPTION_CHARS = 800
MAX_CONTEXT_IMAGES = 6
ROCM_PYTORCH_INDEX_URL = "https://download.pytorch.org/whl/rocm7.2"


@dataclass(frozen=True)
class DeviceSelection:
    """Resolved execution device and backend for the Decision 3.0 model."""

    device: str
    backend: Literal["cpu", "rocm", "cuda"]
    device_name: str | None = None


def _normalize_device_request(
    use_gpu: bool,
    requested_device: str | None,
) -> tuple[str, int | None]:
    if requested_device is None or not requested_device.strip():
        return ("cuda:0", 0) if use_gpu else ("cpu", None)

    raw = requested_device.strip().lower()
    if raw == "cpu":
        return "cpu", None
    if raw in {"gpu", "rocm", "hip", "cuda"}:
        return "cuda:0", 0
    if ":" in raw:
        prefix, idx_str = raw.split(":", 1)
        if prefix in {"gpu", "rocm", "hip", "cuda"} and idx_str.isdigit():
            idx = int(idx_str)
            return f"cuda:{idx}", idx

    raise ValueError(
        f"Unsupported decision device {requested_device!r}. "
        "Expected 'cpu', 'gpu', 'rocm[:N]', 'hip[:N]', or 'cuda[:N]'."
    )


def _import_torch(torch_module: Any | None) -> Any | None:
    if torch_module is not None:
        return torch_module
    try:
        import torch
    except ImportError:
        return None
    return torch


def resolve_decision_device(
    use_gpu: bool = False,
    requested_device: str | None = None,
    torch_module: Any | None = None,
) -> DeviceSelection:
    """Resolve CPU vs opt-in ROCm/CUDA GPU device without ever passing device=None."""
    normalized, device_index = _normalize_device_request(use_gpu, requested_device)
    if normalized == "cpu" or device_index is None:
        return DeviceSelection(device="cpu", backend="cpu", device_name=None)

    torch_mod = _import_torch(torch_module)
    if torch_mod is None:
        raise RuntimeError(
            "GPU execution was requested, but PyTorch is not installed. "
            "Install Decision 3.0 dependencies with `cd pipeline && uv sync --extra "
            "decision-model` "
            f"(for AMD ROCm GPUs: `make setup-decision-model-rocm` using "
            f"{ROCM_PYTORCH_INDEX_URL}), or omit --use-gpu to run on CPU."
        )

    cuda_ns = getattr(torch_mod, "cuda", None)
    if cuda_ns is None or not cuda_ns.is_available():
        raise RuntimeError(
            "GPU execution was requested, but no ROCm or CUDA GPU was detected by PyTorch "
            "(torch.cuda.is_available() is False). "
            "For AMD GPUs, install ROCm PyTorch wheels with `make setup-decision-model-rocm` "
            f"(using {ROCM_PYTORCH_INDEX_URL} for ROCm 7.2), "
            "or omit --use-gpu to run on CPU."
        )

    device_count = int(cuda_ns.device_count())
    if device_index < 0 or device_index >= device_count:
        raise RuntimeError(
            f"Requested GPU device {normalized!r} (index {device_index}), "
            f"but PyTorch sees {device_count} GPU device(s)."
        )

    version_ns = getattr(torch_mod, "version", None)
    hip_version = getattr(version_ns, "hip", None) if version_ns is not None else None
    backend: Literal["rocm", "cuda"] = "rocm" if hip_version else "cuda"
    device_name = str(cuda_ns.get_device_name(device_index))
    return DeviceSelection(
        device=normalized,
        backend=backend,
        device_name=device_name,
    )


def _installed_triton_packages() -> dict[str, str]:
    found: dict[str, str] = {}
    for pkg_name in ("triton", "triton-rocm", "pytorch-triton-rocm"):
        try:
            found[pkg_name] = importlib.metadata.version(pkg_name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return found


def check_triton_health(
    backend: Literal["cpu", "rocm", "cuda"],
    *,
    installed_packages: dict[str, str] | None = None,
    probe_import: Callable[[str], Any] | None = None,
) -> str | None:
    """Verify ROCm Triton installation has no conflicting `triton` / `triton-rocm` packages."""
    if backend != "rocm":
        return None

    pkgs = _installed_triton_packages() if installed_packages is None else installed_packages
    rocm_pkgs = [name for name in ("triton-rocm", "pytorch-triton-rocm") if name in pkgs]

    if "triton" in pkgs and rocm_pkgs:
        rocm_desc = ", ".join(f"{name}=={pkgs[name]}" for name in rocm_pkgs)
        return (
            f"Conflicting Triton packages detected in Python environment: "
            f"triton=={pkgs['triton']} alongside {rocm_desc}. "
            "Both share site-packages/triton/ and cause circular ImportError on ROCm kernels. "
            "Repair the environment with: make setup-decision-model-rocm"
        )

    if rocm_pkgs or probe_import is not None:
        importer = importlib.import_module if probe_import is None else probe_import
        try:
            importer("triton.experimental.gluon")
        except ImportError as exc:
            return (
                f"ROCm Triton runtime import check failed ({exc}). "
                "Repair the environment with: make setup-decision-model-rocm"
            )

    return None


def detect_gpu_environment(torch_module: Any | None = None) -> dict[str, Any]:
    """Inspect PyTorch, Transformers, and ROCm/CUDA GPU availability without downloads."""
    if "transformers" in sys.modules:
        transformers_installed = sys.modules["transformers"] is not None
    else:
        try:
            transformers_installed = importlib.util.find_spec("transformers") is not None
        except (ImportError, ValueError):
            transformers_installed = False

    torch_mod = _import_torch(torch_module)
    if "fla" in sys.modules:
        fla_installed = sys.modules["fla"] is not None
    else:
        try:
            fla_installed = importlib.util.find_spec("fla") is not None
        except (ImportError, ValueError):
            fla_installed = False

    if torch_mod is None:
        return {
            "torch_installed": False,
            "transformers_installed": transformers_installed,
            "flash_linear_attention_installed": fla_installed,
            "gpu_available": False,
            "backend": "cpu",
            "hip_version": None,
            "cuda_version": None,
            "device_count": 0,
            "devices": [],
            "triton_ok": True,
            "triton_issue": None,
        }

    version_ns = getattr(torch_mod, "version", None)
    hip_version = getattr(version_ns, "hip", None) if version_ns is not None else None
    cuda_version = getattr(version_ns, "cuda", None) if version_ns is not None else None
    cuda_ns = getattr(torch_mod, "cuda", None)
    gpu_available = bool(cuda_ns is not None and cuda_ns.is_available())
    device_count = int(cuda_ns.device_count()) if gpu_available and cuda_ns is not None else 0
    devices = (
        [str(cuda_ns.get_device_name(idx)) for idx in range(device_count)]
        if cuda_ns is not None
        else []
    )
    backend: Literal["cpu", "rocm", "cuda"] = (
        ("rocm" if hip_version else "cuda") if gpu_available else "cpu"
    )
    triton_issue = check_triton_health(backend)
    return {
        "torch_installed": True,
        "transformers_installed": transformers_installed,
        "flash_linear_attention_installed": fla_installed,
        "gpu_available": gpu_available,
        "backend": backend,
        "hip_version": hip_version,
        "cuda_version": cuda_version,
        "device_count": device_count,
        "devices": devices,
        "triton_ok": triton_issue is None,
        "triton_issue": triton_issue,
    }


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


def _collect_labeled_images(
    gog: GogFullDetails,
    candidates: list[ScoredCandidate],
) -> tuple[list[str], list[dict[str, Any]]]:
    urls: list[str] = []
    attached_images: list[dict[str, Any]] = []
    seen: set[str] = set()

    gog_img = gog.cover_url or (gog.screenshots[0] if gog.screenshots else None)
    if gog_img:
        seen.add(gog_img)
        urls.append(gog_img)
        attached_images.append(
            {"image_number": len(urls), "entity": "gog_game", "title": gog.title}
        )

    for candidate in candidates:
        if len(urls) >= MAX_CONTEXT_IMAGES:
            break
        img = candidate.steam.header_image or (
            candidate.steam.screenshots[0] if candidate.steam.screenshots else None
        )
        if img and img not in seen:
            seen.add(img)
            urls.append(img)
            attached_images.append(
                {
                    "image_number": len(urls),
                    "entity": "steam_candidate",
                    "option_key": f"app_{candidate.steam.appid}",
                    "name": candidate.steam.name,
                }
            )
    return urls[:MAX_CONTEXT_IMAGES], attached_images[:MAX_CONTEXT_IMAGES]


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
                "false": "No, none of the Steam candidates is the same game as the GOG game.",
                "true": "Yes, the selected Steam candidate is genuinely the same game.",
            },
        },
    }

    images, attached_images = (
        _collect_labeled_images(gog, limited) if include_images else ([], [])
    )
    if attached_images:
        state["attached_images"] = attached_images
    return state, questions, images


def parse_d3_response(
    result: dict[str, Any],
    candidates: list[ScoredCandidate],
    *,
    model_name: str,
    min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY,
    images_sent: int = 0,
    text_only_fallback: bool = False,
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
            images_sent=images_sent,
            text_only_fallback=text_only_fallback,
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
                images_sent=images_sent,
                text_only_fallback=text_only_fallback,
            )

    choice_key = best_ans.get("choice") if isinstance(best_ans, dict) else None
    choice_key_str = str(choice_key) if choice_key else None
    probs = best_ans.get("probabilities", {}) if isinstance(best_ans, dict) else {}
    choice_probabilities = (
        {str(k): round(float(v), 4) for k, v in probs.items()}
        if isinstance(probs, dict)
        else {}
    )
    choice_prob = float(probs.get(choice_key, 0.0) or 0.0) if isinstance(probs, dict) else 0.0
    noul_prob = float(noul_ans.get("noul", 0.0) or 0.0) if isinstance(noul_ans, dict) else 0.0
    clamped_noul = round(max(0.0, min(1.0, noul_prob)), 4)

    key_to_appid = {f"app_{cand.steam.appid}": cand.steam.appid for cand in candidates}
    selected_appid = key_to_appid.get(choice_key_str) if choice_key_str else None

    accepted = selected_appid is not None and noul_prob >= min_noul_probability
    if accepted:
        confidence = round(max(0.0, min(1.0, min(choice_prob, noul_prob))), 4)
        return DecisionVerdict(
            selected_appid=selected_appid,
            candidate_appid=selected_appid,
            is_match=True,
            confidence=confidence,
            noul_probability=clamped_noul,
            model_name=model_name,
            reason=f"selected app_{selected_appid} (choice={choice_prob:.2f}, yes={noul_prob:.2f})",
            choice_key=choice_key_str,
            choice_probabilities=choice_probabilities,
            images_sent=images_sent,
            text_only_fallback=text_only_fallback,
        )

    reject_conf = round(max(0.0, min(1.0, 1.0 - noul_prob)), 4)
    return DecisionVerdict(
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
    )


class D3DecisionVerifier:
    """Lazy-loading HuggingFace Transformers verifier backed by `vllm-sr/d3-mini`."""

    def __init__(
        self,
        model_id: str = DEFAULT_DECISION_MODEL_ID,
        min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY,
        max_description_chars: int = DEFAULT_MAX_DESCRIPTION_CHARS,
        use_gpu: bool = False,
        device: str | None = None,
        model: Any | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        self.model_name = model_id
        self.min_noul_probability = min_noul_probability
        self.max_description_chars = max_description_chars
        self.use_gpu = use_gpu
        self.device = device
        self.device_selection: DeviceSelection | None = None
        self._model = model
        self._on_status = on_status

    def _emit(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        selection = resolve_decision_device(
            use_gpu=self.use_gpu,
            requested_device=self.device,
        )
        triton_issue = check_triton_health(selection.backend)
        if triton_issue is not None:
            raise RuntimeError(triton_issue)
        device_label = (
            f"{selection.backend}:{selection.device} ({selection.device_name})"
            if selection.device_name
            else f"{selection.backend} ({selection.device})"
        )
        self._emit(f"Loading Decision 3.0 model {self.model_name} on {device_label}...")
        t0 = time.monotonic()
        try:
            from transformers import AutoModel
        except ImportError as exc:
            raise RuntimeError(
                "Decision model dependencies are not installed. "
                "Install them with: cd pipeline && uv sync --extra decision-model"
            ) from exc

        try:
            loaded = AutoModel.from_pretrained(
                self.model_name,
                trust_remote_code=True,
                device=selection.device,
            )
        except TypeError:
            loaded = AutoModel.from_pretrained(self.model_name, trust_remote_code=True)
            if hasattr(loaded, "to"):
                loaded = loaded.to(selection.device)
        elapsed = time.monotonic() - t0
        self._emit(f"Loaded Decision 3.0 model {self.model_name} in {elapsed:.1f}s")
        self.device_selection = selection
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
        fell_back_to_text = False
        try:
            result = model.system_one(
                state=state,
                questions=questions,
                images=images or None,
            )
        except ImportError:
            raise
        except Exception as exc:
            if not images:
                raise
            # Retry text-only if a remote image URL fails to fetch or decode.
            self._emit(
                f"Image context failed for GOG {gog.gog_id} ({type(exc).__name__}: {exc}); "
                "retrying Decision 3.0 text-only"
            )
            fell_back_to_text = True
            result = model.system_one(state=state, questions=questions, images=None)

        return parse_d3_response(
            result,
            candidates,
            model_name=self.model_name,
            min_noul_probability=self.min_noul_probability,
            images_sent=len(images),
            text_only_fallback=fell_back_to_text,
        )
