"""Stage 1 modular OpenCV + PyMuPDF document processing pipeline."""

from app.services.cv_pipeline.a4_fitter import (
    A4_DPI,
    A4_HEIGHT_MM,
    A4_HEIGHT_PX,
    A4_WIDTH_MM,
    A4_WIDTH_PX,
    PAPER_DIMENSIONS_MM,
    A4FitResult,
    fit_image_to_a4_canvas,
    fit_image_to_paper_canvas,
    rotate_bgr_right_angle,
    save_a4_png,
)
from app.services.cv_pipeline.auto_crop import auto_crop_document, crop_with_manual_corners
from app.services.cv_pipeline.corner_detection import CornerDetectionResult, detect_document_corners
from app.services.cv_pipeline.document_classifier import (
    DocumentCategory,
    DocumentClassification,
    classify_uploaded_page,
)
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
from app.services.cv_pipeline.image_enhancement import (
    EnhancementOptions,
    enhance_document_image,
    has_active_enhancement,
)
from app.services.cv_pipeline.pdf_processing import inspect_pdf_pages, render_pdf_page_image
from app.services.cv_pipeline.perspective_correction import (
    apply_bounding_box_crop,
    apply_perspective_correction,
    estimate_skew_angle,
    order_corners,
    render_corner_overlay,
)
from app.services.cv_pipeline.print_ready_generator import build_cv_print_ready_pdf
from app.services.cv_pipeline.quality_detection import QualityReport, assess_document_quality

__all__ = [
    "A4_DPI",
    "A4_HEIGHT_MM",
    "A4_HEIGHT_PX",
    "A4_WIDTH_MM",
    "A4_WIDTH_PX",
    "A4FitResult",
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
    "fit_image_to_a4_canvas",
    "inspect_pdf_pages",
    "load_bgr_with_exif",
    "order_corners",
    "prepare_uploaded_document",
    "render_corner_overlay",
    "render_edge_overlay",
    "render_pdf_page_image",
    "rotate_bgr_right_angle",
    "save_a4_png",
    "validate_uploaded_file",
]
