"""AI-powered document edge detection, geometric correction, enhancement, and OCR."""

from app.services.ai_correction.document_corrector import (
    CorrectionResult,
    correct_document_image,
    straighten_page,
)
from app.services.ai_correction.edge_detector import (
    EdgeDetectionResult,
    detect_document_edges,
    draw_edge_overlay,
)
from app.services.ai_correction.image_enhancer import (
    ENHANCEMENT_MODES,
    enhance_document_image,
)
from app.services.ai_correction.ocr_corrector import (
    OcrCorrectionResult,
    apply_suggestion_decisions,
    check_ocr_availability,
    run_ocr_and_spellcheck,
)

__all__ = [
    "CorrectionResult",
    "ENHANCEMENT_MODES",
    "EdgeDetectionResult",
    "OcrCorrectionResult",
    "apply_suggestion_decisions",
    "check_ocr_availability",
    "correct_document_image",
    "detect_document_edges",
    "draw_edge_overlay",
    "enhance_document_image",
    "run_ocr_and_spellcheck",
    "straighten_page",
]
