from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import requests
from PIL import Image

logger = logging.getLogger(__name__)

_PROTECTED_CONTEXT_LABELS = {
    "name",
    "father",
    "mother",
    "husband",
    "wife",
    "dob",
    "address",
    "addr",
    "signature",
    "signed",
    "sign",
    "mr",
    "mrs",
    "ms",
    "dr",
    "shri",
    "smt",
    "s/o",
    "d/o",
    "w/o",
    "c/o",
    "id",
    "pan",
    "aadhaar",
    "uid",
    "passport",
    "license",
    "account",
    "ifsc",
    "gst",
    "roll",
    "reg",
}

_WORD_RE = re.compile(r"[A-Za-z0-9@._:/'-]+")
_ALPHA_WORD_RE = re.compile(r"^[A-Za-z]+$")
_EMAIL_OR_URL_RE = re.compile(r"(@|https?://|www\.|\.[a-z]{2,4}$)", re.IGNORECASE)
_DATE_OR_NUM_RE = re.compile(r"\d")


@dataclass
class OcrSuggestion:
    id: str
    original_word: str
    line_number: int
    char_start: int
    char_end: int
    candidates: List[str]
    selected_correction: Optional[str]
    confidence: Optional[float]
    protected: bool
    protected_reason: Optional[str]
    requires_manual_review: bool
    status: str = "pending"  # pending | accepted | rejected | manual_review


@dataclass
class OcrCorrectionResult:
    status: str  # completed | unavailable | failed | skipped
    source: str  # tesseract_ocr | pdf_vector_text | none
    original_text: str
    suggested_text: str
    suggestions: List[OcrSuggestion] = field(default_factory=list)
    word_count: int = 0
    flagged_count: int = 0
    protected_count: int = 0
    average_confidence: Optional[float] = None
    spell_engine: str = "pyspellchecker"
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "source": self.source,
            "original_text": self.original_text,
            "suggested_text": self.suggested_text,
            "suggestions": [asdict(s) for s in self.suggestions],
            "word_count": self.word_count,
            "flagged_count": self.flagged_count,
            "protected_count": self.protected_count,
            "average_confidence": self.average_confidence,
            "spell_engine": self.spell_engine,
            "error_message": self.error_message,
        }


def configure_tesseract_cmd() -> Optional[str]:
    """Locate the Tesseract OCR executable and configure pytesseract if found."""
    import pytesseract

    env_cmd = os.environ.get("KIOSK_TESSERACT_CMD", "").strip()
    if env_cmd and Path(env_cmd).exists():
        pytesseract.pytesseract.tesseract_cmd = env_cmd
        return env_cmd

    found = shutil.which("tesseract")
    if found:
        pytesseract.pytesseract.tesseract_cmd = found
        return found

    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        "/usr/bin/tesseract",
        "/usr/local/bin/tesseract",
    ):
        if Path(candidate).exists():
            pytesseract.pytesseract.tesseract_cmd = candidate
            return candidate
    return None


@lru_cache(maxsize=1)
def check_ocr_availability() -> Dict[str, Any]:
    """Report OCR and spellcheck engine availability without throwing (cached per process)."""
    tess_cmd = configure_tesseract_cmd()
    tess_version = None
    if tess_cmd:
        try:
            import pytesseract

            tess_version = str(pytesseract.get_tesseract_version())
        except Exception:
            tess_version = "detected"

    lt_url = os.environ.get("KIOSK_LANGUAGETOOL_URL", "").strip()
    spell_ready = False
    try:
        from spellchecker import SpellChecker  # noqa: F401

        spell_ready = True
    except Exception:
        spell_ready = False

    return {
        "tesseract_available": bool(tess_cmd),
        "tesseract_cmd": tess_cmd,
        "tesseract_version": tess_version,
        "spellchecker_available": spell_ready,
        "languagetool_url": lt_url or None,
    }


def _prepare_image_for_ocr(bgr: np.ndarray) -> Image.Image:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if len(bgr.shape) == 3 else bgr
    h, w = gray.shape[:2]
    # Upscale small scans slightly so Tesseract reads small printed text reliably
    if max(h, w) < 1200:
        scale = min(2.0, 1400.0 / float(max(h, w, 1)))
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
    denoised = cv2.bilateralFilter(gray, 5, 30, 30)
    return Image.fromarray(denoised)


def extract_text_tesseract(
    bgr: np.ndarray,
    *,
    timeout_seconds: int = 20,
    lang: str = "eng",
) -> Tuple[str, List[Tuple[str, float]], Optional[float], Optional[str]]:
    """
    Extract text and per-word confidence using Tesseract OCR.
    Returns `(text, word_confidences, avg_confidence, error_msg)`.
    """
    if not configure_tesseract_cmd():
        return "", [], None, "Tesseract OCR binary is not installed on this host."

    try:
        import pytesseract

        pil_img = _prepare_image_for_ocr(bgr)
        data = pytesseract.image_to_data(
            pil_img,
            lang=lang,
            output_type=pytesseract.Output.DICT,
            timeout=timeout_seconds,
        )
        raw_text = pytesseract.image_to_string(
            pil_img,
            lang=lang,
            timeout=timeout_seconds,
        )

        word_confs: List[Tuple[str, float]] = []
        n_boxes = len(data.get("text", []))
        for i in range(n_boxes):
            txt = (data["text"][i] or "").strip()
            if not txt:
                continue
            try:
                conf = float(data["conf"][i])
            except Exception:
                conf = -1.0
            if conf >= 0:
                word_confs.append((txt, conf))

        avg_conf = round(sum(c for _, c in word_confs) / len(word_confs), 1) if word_confs else None
        return raw_text.strip(), word_confs, avg_conf, None
    except Exception as exc:
        logger.warning("Tesseract OCR extraction failed: %s", exc)
        return "", [], None, f"OCR extraction failed: {exc}"


def _is_protected_token(
    token: str,
    *,
    prev_word: str,
    at_sentence_start: bool,
) -> Optional[str]:
    """
    Identify official/sensitive entities that MUST NEVER be auto-corrected:
    numbers, dates, IDs, codes, all-caps acronyms, URLs/emails, and proper names/addresses.
    """
    if len(token) <= 2:
        return "Short token / code"
    if _DATE_OR_NUM_RE.search(token):
        return "Numeric / date / ID entity"
    if _EMAIL_OR_URL_RE.search(token):
        return "Email / URL / address token"
    if not _ALPHA_WORD_RE.match(token):
        return "Symbolic / structured identifier"
    if token.isupper() and len(token) >= 2:
        return "Uppercase acronym / official code"

    prev_clean = prev_word.lower().rstrip(":.")
    if prev_clean in _PROTECTED_CONTEXT_LABELS:
        return "Official field value (name/ID/address/signature)"

    # Capitalized word mid-sentence is likely a proper noun (person name, city, organization)
    if token[0].isupper() and not at_sentence_start:
        return "Proper noun / capitalized name"

    return None


def _check_with_languagetool(text: str, lt_url: str) -> Optional[List[Dict[str, Any]]]:
    try:
        resp = requests.post(
            f"{lt_url.rstrip('/')}/v2/check",
            data={"text": text, "language": "en-US"},
            timeout=4,
        )
        if resp.status_code != 200:
            return None
        return resp.json().get("matches", [])
    except Exception as exc:
        logger.debug("LanguageTool endpoint unavailable, falling back to offline spellchecker: %s", exc)
        return None


_SPELLCHECKER_SINGLETON = None


def _get_spellchecker():
    global _SPELLCHECKER_SINGLETON
    if _SPELLCHECKER_SINGLETON is None:
        from spellchecker import SpellChecker

        _SPELLCHECKER_SINGLETON = SpellChecker(language="en")
    return _SPELLCHECKER_SINGLETON


def _build_suggested_text(original_text: str, suggestions: List[OcrSuggestion]) -> str:
    """Reconstruct text replacing ONLY non-protected suggestions whose status == 'accepted'."""
    accepted = [
        s
        for s in suggestions
        if not s.protected and s.status == "accepted" and s.selected_correction
    ]
    if not accepted:
        return original_text

    accepted.sort(key=lambda s: s.char_start)
    parts: List[str] = []
    cursor = 0
    for s in accepted:
        if s.char_start < cursor or s.char_end > len(original_text):
            continue
        parts.append(original_text[cursor : s.char_start])
        parts.append(s.selected_correction or s.original_word)
        cursor = s.char_end
    parts.append(original_text[cursor:])
    return "".join(parts)


def analyze_and_suggest_corrections(
    original_text: str,
    word_confidences: Optional[List[Tuple[str, float]]] = None,
    *,
    source: str = "tesseract_ocr",
    average_confidence: Optional[float] = None,
) -> OcrCorrectionResult:
    """
    Detect spelling errors and unreadable/low-confidence tokens while preserving
    original_text untouched and protecting names, numbers, dates, IDs, and signatures.
    """
    if not original_text or not original_text.strip():
        return OcrCorrectionResult(
            status="completed",
            source=source,
            original_text="",
            suggested_text="",
            suggestions=[],
            word_count=0,
            flagged_count=0,
            protected_count=0,
            average_confidence=average_confidence,
            spell_engine="none",
        )

    conf_lookup: Dict[str, List[float]] = {}
    if word_confidences:
        for w, c in word_confidences:
            conf_lookup.setdefault(w, []).append(c)

    # Compute line start offsets
    line_starts = [0]
    for idx, ch in enumerate(original_text):
        if ch == "\n":
            line_starts.append(idx + 1)

    def _line_for(offset: int) -> int:
        line_no = 1
        for ls in line_starts:
            if ls <= offset:
                line_no += 1
            else:
                break
        return line_no - 1

    lt_url = os.environ.get("KIOSK_LANGUAGETOOL_URL", "").strip()
    lt_matches = _check_with_languagetool(original_text, lt_url) if lt_url else None
    spell_engine = "languagetool" if lt_matches is not None else "pyspellchecker"

    suggestions: List[OcrSuggestion] = []
    protected_count = 0
    flagged_count = 0
    word_count = 0

    if lt_matches is not None:
        for idx, m in enumerate(lt_matches):
            offset = int(m.get("offset", 0))
            length = int(m.get("length", 0))
            if length <= 0 or offset + length > len(original_text):
                continue
            token = original_text[offset : offset + length]
            before = original_text[max(0, offset - 30) : offset].strip()
            prev_word = before.split()[-1] if before.split() else ""
            at_start = offset == 0 or original_text[max(0, offset - 2) : offset] in (". ", "! ", "? ", "\n")
            prot_reason = _is_protected_token(token, prev_word=prev_word, at_sentence_start=at_start)
            repls = [r.get("value", "") for r in m.get("replacements", [])[:4] if r.get("value")]
            conf_list = conf_lookup.get(token)
            w_conf = conf_list.pop(0) if conf_list else None
            if prot_reason:
                protected_count += 1
                suggestions.append(
                    OcrSuggestion(
                        id=f"sug_{idx + 1}",
                        original_word=token,
                        line_number=_line_for(offset),
                        char_start=offset,
                        char_end=offset + length,
                        candidates=[],
                        selected_correction=None,
                        confidence=w_conf,
                        protected=True,
                        protected_reason=prot_reason,
                        requires_manual_review=True,
                        status="manual_review",
                    )
                )
            elif repls:
                flagged_count += 1
                low_ocr = w_conf is not None and w_conf < 70.0
                suggestions.append(
                    OcrSuggestion(
                        id=f"sug_{idx + 1}",
                        original_word=token,
                        line_number=_line_for(offset),
                        char_start=offset,
                        char_end=offset + length,
                        candidates=repls,
                        selected_correction=repls[0],
                        confidence=w_conf,
                        protected=False,
                        protected_reason=None,
                        requires_manual_review=low_ocr or token[0].isupper(),
                        status="pending",
                    )
                )
        word_count = len(_WORD_RE.findall(original_text))
    else:
        spell = _get_spellchecker()
        matches = list(_WORD_RE.finditer(original_text))
        word_count = len(matches)
        prev_tok = ""
        for idx, m in enumerate(matches):
            token = m.group(0)
            start, end = m.start(), m.end()
            prefix_slice = original_text[max(0, start - 3) : start]
            at_start = start == 0 or "\n" in prefix_slice or ". " in prefix_slice or "! " in prefix_slice or "? " in prefix_slice
            conf_list = conf_lookup.get(token)
            w_conf = conf_list.pop(0) if conf_list else None
            prot_reason = _is_protected_token(token, prev_word=prev_tok, at_sentence_start=at_start)
            prev_tok = token

            if prot_reason:
                if w_conf is not None and w_conf < 65.0:
                    protected_count += 1
                    suggestions.append(
                        OcrSuggestion(
                            id=f"sug_{idx + 1}",
                            original_word=token,
                            line_number=_line_for(start),
                            char_start=start,
                            char_end=end,
                            candidates=[],
                            selected_correction=None,
                            confidence=w_conf,
                            protected=True,
                            protected_reason=f"{prot_reason} (low OCR confidence {w_conf:.0f}%)",
                            requires_manual_review=True,
                            status="manual_review",
                        )
                    )
                continue

            lower = token.lower()
            if lower in spell:
                if w_conf is not None and w_conf < 60.0:
                    flagged_count += 1
                    suggestions.append(
                        OcrSuggestion(
                            id=f"sug_{idx + 1}",
                            original_word=token,
                            line_number=_line_for(start),
                            char_start=start,
                            char_end=end,
                            candidates=[],
                            selected_correction=None,
                            confidence=w_conf,
                            protected=False,
                            protected_reason=None,
                            requires_manual_review=True,
                            status="manual_review",
                        )
                    )
                continue

            cands_raw = list(spell.candidates(lower) or [])
            best = spell.correction(lower)
            ordered_cands: List[str] = []
            if best and best != lower:
                ordered_cands.append(best)
            for c in cands_raw:
                if c != lower and c not in ordered_cands:
                    ordered_cands.append(c)
                if len(ordered_cands) >= 3:
                    break

            # Preserve sentence-start capitalization in suggestion
            if token[0].isupper():
                ordered_cands = [c.capitalize() for c in ordered_cands]

            if ordered_cands or (w_conf is not None and w_conf < 70.0):
                flagged_count += 1
                suggestions.append(
                    OcrSuggestion(
                        id=f"sug_{idx + 1}",
                        original_word=token,
                        line_number=_line_for(start),
                        char_start=start,
                        char_end=end,
                        candidates=ordered_cands,
                        selected_correction=ordered_cands[0] if ordered_cands else None,
                        confidence=w_conf,
                        protected=False,
                        protected_reason=None,
                        requires_manual_review=bool((w_conf is not None and w_conf < 70.0) or not ordered_cands or token[0].isupper()),
                        status="pending" if ordered_cands else "manual_review",
                    )
                )

    return OcrCorrectionResult(
        status="completed",
        source=source,
        original_text=original_text,
        suggested_text=original_text,  # Only changes once user explicitly accepts suggestions
        suggestions=suggestions,
        word_count=word_count,
        flagged_count=flagged_count,
        protected_count=protected_count,
        average_confidence=average_confidence,
        spell_engine=spell_engine,
    )


def run_ocr_and_spellcheck(
    bgr: Optional[np.ndarray],
    *,
    vector_text: Optional[str] = None,
    timeout_seconds: int = 20,
) -> OcrCorrectionResult:
    """
    Run Tesseract OCR (for scanned/image pages) or analyze extracted vector text
    if Tesseract is unnecessary/unavailable, then detect spelling errors safely.
    """
    if bgr is not None:
        text, word_confs, avg_conf, err = extract_text_tesseract(bgr, timeout_seconds=timeout_seconds)
        if err is None:
            return analyze_and_suggest_corrections(
                text,
                word_confs,
                source="tesseract_ocr",
                average_confidence=avg_conf,
            )
        if vector_text and vector_text.strip():
            res = analyze_and_suggest_corrections(
                vector_text.strip(),
                None,
                source="pdf_vector_text",
                average_confidence=100.0,
            )
            res.error_message = err
            return res
        return OcrCorrectionResult(
            status="unavailable" if "not installed" in err else "failed",
            source="none",
            original_text="",
            suggested_text="",
            error_message=err,
        )

    if vector_text and vector_text.strip():
        return analyze_and_suggest_corrections(
            vector_text.strip(),
            None,
            source="pdf_vector_text",
            average_confidence=100.0,
        )

    return OcrCorrectionResult(
        status="failed",
        source="none",
        original_text="",
        suggested_text="",
        error_message="No image or text content available for OCR.",
    )


def apply_suggestion_decisions(
    ocr_dict: Dict[str, Any],
    decisions: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Apply user accept/reject decisions onto a serialized OcrCorrectionResult dict
    without ever modifying protected entities or the original document.
    """
    updated = dict(ocr_dict)
    raw_suggestions = [dict(s) for s in ocr_dict.get("suggestions", [])]
    parsed_for_build: List[OcrSuggestion] = []

    for s in raw_suggestions:
        sid = s.get("id")
        if sid in decisions and not s.get("protected", False):
            dec = decisions[sid]
            action = dec.get("action")
            if action == "accept":
                chosen = dec.get("replacement") or s.get("selected_correction") or (s.get("candidates") or [None])[0]
                if chosen:
                    s["selected_correction"] = chosen
                    s["status"] = "accepted"
            elif action == "reject":
                s["status"] = "rejected"
            elif action == "reset":
                s["status"] = "pending"

        parsed_for_build.append(
            OcrSuggestion(
                id=s["id"],
                original_word=s["original_word"],
                line_number=s["line_number"],
                char_start=s["char_start"],
                char_end=s["char_end"],
                candidates=s.get("candidates", []),
                selected_correction=s.get("selected_correction"),
                confidence=s.get("confidence"),
                protected=bool(s.get("protected", False)),
                protected_reason=s.get("protected_reason"),
                requires_manual_review=bool(s.get("requires_manual_review", False)),
                status=s.get("status", "pending"),
            )
        )

    updated["suggestions"] = raw_suggestions
    updated["suggested_text"] = _build_suggested_text(ocr_dict.get("original_text", ""), parsed_for_build)
    return updated
