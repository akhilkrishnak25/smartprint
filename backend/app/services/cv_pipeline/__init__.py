"""Stage 1 modular OpenCV + PyMuPDF document processing pipeline."""

from app.services.cv_pipeline.auto_crop import auto_crop_document, crop_with_manual_corners
from app.services.cv_pipeline.corner_detection import CornerDetectionResult, detect_document_corners
from app.services.cv_pipeline.document_upload import (
    DocumentPageInput,
    PreparedUploadDocument,
    load_bgr_with_exif,
    prepare_uploaded_document,
    validate_uploaded_file,
)
from app.services.cv_pipeline.docres_service import (
    DocResCapabilities,
    DocResRunResult,
    probe_docres_capabilities,
    run_docres_enhancement,
)
from app.services.cv_pipeline.edge_detection import EdgeDetectionMaps, detect_document_edges, render_edge_overlay
from app.services.cv_pipeline.image_enhancement import EnhancementOptions, enhance_document_image
from app.services.cv_pipeline.pdf_processing import inspect_pdf_pages, render_pdf_page_image
from app.services.cv_pipeline.perspective_correction import (
    apply_perspective_correction,
    estimate_skew_angle,
    order_corners,
    render_corner_overlay,
)
from app.services.cv_pipeline.print_ready_generator import build_cv_print_ready_pdf
from app.services.cv_pipeline.quality_detection import QualityReport, assess_document_quality

__all__ = [
    "CornerDetectionResult",
    "DocumentPageInput",
    "EdgeDetectionMaps",
    "EnhancementOptions",
    "PreparedUploadDocument",
    "QualityReport",
    "apply_perspective_correction",
    "assess_document_quality",
    "auto_crop_document",
    "build_cv_print_ready_pdf",
    "crop_with_manual_corners",
    "detect_document_corners",
    "detect_document_edges",
    "enhance_document_image",
    "estimate_skew_angle",
    "inspect_pdf_pages",
    "load_bgr_with_exif",
    "order_corners",
    "prepare_uploaded_document",
    "render_corner_overlay",
    "render_edge_overlay",
    "render_pdf_page_image",
    "validate_uploaded_file",
]
