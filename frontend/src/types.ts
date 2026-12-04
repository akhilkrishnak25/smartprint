export interface PrinterStatusPublic {
  printer_name: string;
  is_available: boolean;
  status: string;
  message: string;
  supports_color: boolean;
  supports_duplex: boolean;
  supported_paper_sizes: string[];
  max_copies: number;
}

export interface KioskConfig {
  app_name: string;
  kiosk_id: string;
  kiosk_location: string;
  kiosk_title: string;
  default_language: string;
  session_timeout_seconds: number;
  qr_token_ttl_seconds: number;
  public_base_url: string;
  permanent_qr_url: string;
  permanent_qr_image_base64: string;
  controller_online: boolean;
  max_upload_size_mb: number;
  max_page_count: number;
  allowed_extensions: string[];
  maintenance_mode: boolean;
  queue_paused: boolean;
  payment_mode: string;
  currency: string;
  currency_symbol: string;
  starting_price_per_page: string;
  max_copies: number;
  queue_length: number;
  printer: PrinterStatusPublic;
}

export interface SessionInfo {
  session_id: string;
  source_mode: 'usb' | 'mobile';
  kiosk_id: string;
  expires_in_seconds: number;
  created_at: string;
}

export interface QrSessionInfo {
  qr_token: string;
  kiosk_id: string;
  mobile_url: string;
  qr_image_base64: string;
  expires_in_seconds: number;
  expires_at: string;
}

export interface UsbDrive {
  drive_id: string;
  label: string;
  mount_path: string;
  free_bytes?: number | null;
}

export interface UsbFileEntry {
  name: string;
  relative_path: string;
  is_dir: boolean;
  size_bytes: number;
  extension: string;
  modified_ts: number;
}

export interface UsbBrowseResult {
  drive: UsbDrive;
  current_path: string;
  entries: UsbFileEntry[];
}

export interface PrintJobPage {
  id: number;
  page_number: number;
  display_order: number;
  is_selected: boolean;
  is_blank_detected: boolean;
  blank_confidence: number;
  auto_rotation_deg: number;
  user_rotation_deg: number;
  skew_angle_deg: number;
  perspective_applied: boolean;
  recommended_orientation: string;
  margin_warning?: string | null;
  processing_note?: string | null;
  differs_from_original: boolean;
}

export interface PrintJob {
  id: string;
  session_id: string;
  kiosk_id: string;
  source_mode: 'usb' | 'mobile' | string;
  original_filename: string;
  file_extension: string;
  file_size_bytes: number;
  total_pages: number;
  selected_pages_count: number;
  use_adjusted_version: boolean;
  has_alignment_changes: boolean;
  has_blank_pages: boolean;
  blank_pages_confirmed: boolean;
  processing_summary?: string | null;
  paper_size: 'A4' | 'A3' | 'Letter' | 'Legal';
  color_mode: 'bw' | 'color';
  print_side: 'single' | 'double';
  copies: number;
  scaling: 'fit' | 'actual';
  orientation: 'auto' | 'portrait' | 'landscape';
  total_cost: string;
  currency: string;
  pricing_breakdown: {
    unit_page_price?: string;
    breakdown_lines?: Array<{ label: string; value: string }>;
  };
  status: string;
  payment_status: string;
  printer_status: string;
  printer_name?: string | null;
  priority: number;
  queue_position?: number | null;
  jobs_ahead: number;
  estimated_wait_seconds: number;
  failure_reason?: string | null;
  created_at: string;
  updated_at: string;
  queued_at?: string | null;
  printing_started_at?: string | null;
  completed_at?: string | null;
  pages: PrintJobPage[];
}

export interface JobLiveEvent {
  job_id: string;
  source_mode: string;
  status: string;
  payment_status: string;
  printer_status: string;
  printer_name?: string | null;
  queue_position?: number | null;
  jobs_ahead: number;
  estimated_wait_seconds: number;
  total_in_queue: number;
  failure_reason?: string | null;
  updated_at?: string | null;
  completed_at?: string | null;
}

export interface PriceQuote {
  job_id: string;
  document_name: string;
  printable_pages: number;
  copies: number;
  color_mode: string;
  paper_size: string;
  print_side: string;
  currency: string;
  currency_symbol: string;
  unit_page_price: string;
  paper_multiplier: string;
  side_multiplier: string;
  subtotal: string;
  total_cost: string;
  minimum_payment_applied: boolean;
  breakdown_lines: Array<{ label: string; value: string }>;
}

export interface PaymentTransaction {
  transaction_ref: string;
  print_job_id: string;
  provider: string;
  mode: string;
  method: string;
  amount: string;
  currency: string;
  status: string;
  upi_qr_payload?: string | null;
  qr_image_base64?: string | null;
  provider_payment_id?: string | null;
  failure_reason?: string | null;
  receipt_token?: string | null;
  verified_at?: string | null;
  expires_at?: string | null;
  created_at: string;
}

export interface ReceiptData {
  app_name: string;
  transaction_ref: string;
  print_job_id: string;
  receipt_token: string;
  timestamp: string;
  pages: number;
  color_mode: string;
  paper_size: string;
  print_side: string;
  copies: number;
  amount_paid: string;
  currency: string;
  currency_symbol: string;
  payment_status: string;
  qr_image_base64: string;
}

export type KioskScreen =
  | 'welcome'
  | 'usb_browser'
  | 'upload'
  | 'processing'
  | 'preview'
  | 'settings'
  | 'summary'
  | 'payment'
  | 'printing'
  | 'success'
  | 'error';

export type EnhancementMode =
  | 'original'
  | 'auto_enhance'
  | 'black_white'
  | 'grayscale'
  | 'high_clarity';

export interface OcrSuggestion {
  id: string;
  original_word: string;
  line_number: number;
  char_start: number;
  char_end: number;
  candidates: string[];
  selected_correction?: string | null;
  confidence?: number | null;
  protected: boolean;
  protected_reason?: string | null;
  requires_manual_review: boolean;
  status: 'pending' | 'accepted' | 'rejected' | 'manual_review';
}

export interface OcrResult {
  status: 'completed' | 'unavailable' | 'failed' | 'skipped';
  source: 'tesseract_ocr' | 'pdf_vector_text' | 'none';
  original_text: string;
  suggested_text: string;
  suggestions: OcrSuggestion[];
  word_count: number;
  flagged_count: number;
  protected_count: number;
  average_confidence?: number | null;
  spell_engine: string;
  error_message?: string | null;
}

export interface AiPageResult {
  page_id: number;
  page_number: number;
  edge_detected: boolean;
  edge_method: string;
  edge_confidence: number;
  fallback_reason?: string | null;
  corners?: number[][] | null;
  normalized_corners?: number[][] | null;
  cropped: boolean;
  perspective_applied: boolean;
  deskew_angle_deg: number;
  rotation_deg: number;
  enhancement_mode: EnhancementMode;
  differs_from_original?: boolean;
  notes: string[];
  ocr?: OcrResult | null;
}

export interface AiCorrectionState {
  job_id: string;
  enabled: boolean;
  status: string;
  fallback_to_original: boolean;
  options?: {
    auto_detect_edges: boolean;
    auto_crop: boolean;
    auto_straighten: boolean;
    enhancement_mode: EnhancementMode;
    run_ocr: boolean;
  };
  edge_detection_status: string;
  edges_detected_count: number;
  edges_failed_count: number;
  ocr_status: string;
  processing_time_ms: number;
  error_message?: string | null;
  pages: AiPageResult[];
}

export interface AiJobEnvelope {
  job_id: string;
  is_raster_source: boolean;
  use_adjusted_version: boolean;
  engine: {
    tesseract_available: boolean;
    tesseract_version?: string | null;
    spellchecker_available: boolean;
  };
  state: AiCorrectionState | null;
}

export interface AdminAiMetrics {
  ai_correction_status: string;
  ocr_processing_status: string;
  engine: {
    tesseract_available: boolean;
    tesseract_version?: string | null;
    spellchecker_available: boolean;
    languagetool_url?: string | null;
  };
  documents_processed: number;
  successful_edge_detections: number;
  failed_edge_detections: number;
  ocr_completed_jobs: number;
  ocr_failed_jobs: number;
  avg_processing_time_ms: number;
  error_count: number;
  recent_errors: Array<{
    job_id: string;
    error_message: string;
    edge_detection_status: string;
    ocr_status: string;
    updated_at: string;
  }>;
  recent_jobs: Array<{
    job_id: string;
    enhancement_mode: string;
    edge_detection_status: string;
    edges_detected_count: number;
    edges_failed_count: number;
    ocr_status: string;
    ocr_issues_count: number;
    processing_time_ms: number;
    error_message?: string | null;
    updated_at: string;
  }>;
}

