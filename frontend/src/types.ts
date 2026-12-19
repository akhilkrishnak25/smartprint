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

export type CvEnhancementMode =
  | 'original'
  | 'color_enhanced'
  | 'grayscale'
  | 'black_white';

export type DocumentCategory =
  | 'normal_photo'
  | 'paper_document_photo'
  | 'scanned_document'
  | 'screenshot'
  | 'well_defined_pdf'
  | 'scanned_pdf';

export type PaperTargetSize =
  | 'original'
  | 'A4'
  | 'A3'
  | 'A5'
  | 'Letter'
  | 'Legal'
  | 'custom';

export interface CvClassification {
  document_type: DocumentCategory;
  label: string;
  confidence: number;
  recommended_mode: 'original' | 'ai';
  description: string;
  is_digital_pdf?: boolean;
  hints?: string[];
}

export interface CvProcessingOptions {
  edge_detection: boolean;
  auto_crop: boolean;
  perspective_correction: boolean;
  manual_crop: boolean;
  enhancement_enabled: boolean;
}

export interface CvQualityReport {
  blur_variance: number;
  is_blurry: boolean;
  width_px: number;
  height_px: number;
  estimated_dpi: number;
  is_low_resolution: boolean;
  brightness_mean: number;
  is_too_dark: boolean;
  is_overexposed: boolean;
  contrast_range: number;
  is_low_contrast: boolean;
  boundary_valid: boolean;
  crop_edge_clipped: boolean;
  overall_status: 'good' | 'warnings' | 'needs_review';
  warnings: string[];
}

export interface CvA4OutputMeta {
  width_px: number;
  height_px: number;
  dpi: number;
  width_mm: number;
  height_mm: number;
  content_width_px: number;
  content_height_px: number;
  x_offset_px: number;
  y_offset_px: number;
  scale_factor: number;
  rotation_deg: number;
}

export interface CvPageState {
  page_id: number;
  page_number: number;
  source_type: 'image' | 'scanned_pdf' | 'digital_pdf';
  processing_mode?: 'original' | 'ai';
  classification?: CvClassification;
  options?: CvProcessingOptions;
  paper_size?: PaperTargetSize;
  custom_width_mm?: number | null;
  custom_height_mm?: number | null;
  edge_detected: boolean;
  confidence: number;
  method: string;
  corners_norm: number[][];
  needs_manual_adjustment: boolean;
  reason?: string | null;
  cropped: boolean;
  perspective_applied: boolean;
  skew_angle_deg: number;
  rotation_deg?: number;
  a4_output?: CvA4OutputMeta | null;
  enhancement: {
    enabled?: boolean;
    mode: CvEnhancementMode;
    brightness: number;
    contrast: number;
    sharpness?: number;
    denoise: boolean;
    grayscale?: boolean;
    document_clarity?: boolean;
    clahe: boolean;
    sharpen: boolean;
    normalize_background: boolean;
  };
  differs_from_original: boolean;
  preview_stale?: boolean;
  selected_output?: 'original' | 'opencv' | 'docres';
  docres?: DocResPageMeta | null;
  quality: CvQualityReport;
  notes: string[];
}

export type DocResTask =
  | 'deshadowing'
  | 'dewarping'
  | 'deblurring'
  | 'appearance'
  | 'binarization'
  | 'end2end';

export interface DocResCapabilities {
  available: boolean;
  torch_available: boolean;
  device: string;
  repo_present: boolean;
  docres_weights_present: boolean;
  mbd_weights_present: boolean;
  sufficient_memory: boolean;
  available_ram_gb: number;
  repo_dir: string;
  weights_dir: string;
  supported_tasks: string[];
  fallback_mode: string;
  reason?: string | null;
}

export interface DocResPageMeta {
  task: DocResTask;
  executed_engine: 'docres' | 'opencv_fallback';
  fallback_used: boolean;
  device: string;
  notes: string[];
}

export interface CvJobState {
  job_id: string;
  stage: string;
  processing_mode?: 'original' | 'ai';
  processing_time_ms: number;
  pages: CvPageState[];
}

