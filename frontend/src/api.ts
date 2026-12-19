import type {
  CvEnhancementMode,
  CvJobState,
  DocResCapabilities,
  DocResTask,
  KioskConfig,
  PaperTargetSize,
  PaymentTransaction,
  PriceQuote,
  PrintJob,
  QrSessionInfo,
  ReceiptData,
  SessionInfo,
  UsbBrowseResult,
  UsbDrive,
} from './types';

export class ApiError extends Error {
  status: number;
  code?: string;
  filename?: string;

  constructor(message: string, status: number, code?: string, filename?: string) {
    super(message);
    this.status = status;
    this.code = code;
    this.filename = filename;
  }
}

async function parseError(res: Response): Promise<never> {
  let msg = `Request failed (${res.status})`;
  let code: string | undefined;
  let filename: string | undefined;
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string') {
      msg = data.detail;
    } else if (data?.detail && typeof data.detail === 'object') {
      msg = data.detail.message || msg;
      code = data.detail.code;
      filename = data.detail.filename;
    }
  } catch {
    // ignore non-json
  }
  throw new ApiError(msg, res.status, code, filename);
}

export async function fetchKioskConfig(kioskId?: string): Promise<KioskConfig> {
  const q = kioskId ? `?kiosk_id=${encodeURIComponent(kioskId)}` : '';
  const res = await fetch(`/api/kiosk/config${q}`);
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function fetchPublicQueueSummary(kioskId?: string): Promise<{
  kiosk_id: string;
  queue_paused: boolean;
  waiting_count: number;
  currently_printing_job_id: string | null;
}> {
  const q = kioskId ? `?kiosk_id=${encodeURIComponent(kioskId)}` : '';
  const res = await fetch(`/api/kiosk/queue-summary${q}`);
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function createKioskSession(
  sourceMode: 'usb' | 'mobile' = 'usb',
  kioskId?: string,
): Promise<SessionInfo> {
  const res = await fetch('/api/kiosk/session', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_mode: sourceMode, kiosk_id: kioskId }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function createQrSession(): Promise<QrSessionInfo> {
  const res = await fetch('/api/kiosk/qr-session', { method: 'POST' });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function exchangeQrToken(qrToken: string, kioskId?: string): Promise<SessionInfo> {
  const res = await fetch('/api/kiosk/qr-exchange', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ qr_token: qrToken, kiosk_id: kioskId }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function resetKioskSession(sessionId: string): Promise<void> {
  await fetch('/api/kiosk/session/reset', {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
}

// --- USB Mode APIs ---

export async function listUsbDrives(sessionId: string): Promise<UsbDrive[]> {
  const res = await fetch('/api/usb/drives', {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function browseUsbDirectory(
  sessionId: string,
  driveId: string,
  path: string = '',
): Promise<UsbBrowseResult> {
  const params = new URLSearchParams({ drive_id: driveId, path });
  const res = await fetch(`/api/usb/browse?${params.toString()}`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function importUsbFiles(
  sessionId: string,
  driveId: string,
  filePaths: string[],
  passwordsMap?: Record<string, string>,
): Promise<PrintJob> {
  const res = await fetch('/api/usb/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ drive_id: driveId, file_paths: filePaths, passwords_map: passwordsMap }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function ejectUsbDrive(
  sessionId: string,
  driveId: string,
): Promise<{ ejected: boolean; message: string }> {
  const res = await fetch('/api/usb/eject', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ drive_id: driveId }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

// --- Upload & Document Processing ---

export interface UploadControllerHandle {
  promise: Promise<PrintJob>;
  abort: () => void;
}

export function uploadDocumentsCancelable(
  sessionId: string,
  files: File[],
  passwords: Record<string, string>,
  onProgress: (pct: number) => void,
): UploadControllerHandle {
  const xhr = new XMLHttpRequest();

  const promise = new Promise<PrintJob>((resolve, reject) => {
    xhr.open('POST', '/api/documents/upload');
    xhr.setRequestHeader('X-Kiosk-Session', sessionId);

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable) {
        onProgress(Math.round((evt.loaded / evt.total) * 100));
      }
    };

    xhr.onload = () => {
      try {
        const data = JSON.parse(xhr.responseText || '{}');
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data as PrintJob);
        } else {
          const detail = data?.detail;
          if (typeof detail === 'object' && detail !== null) {
            reject(new ApiError(detail.message || 'Upload failed', xhr.status, detail.code, detail.filename));
          } else {
            reject(new ApiError(detail || `Upload failed (${xhr.status})`, xhr.status));
          }
        }
      } catch {
        const fallbackMsg =
          xhr.status >= 500
            ? `Server is temporarily busy or ran out of memory processing this file (HTTP ${xhr.status}). Please retry or try a smaller PDF.`
            : 'Unexpected server response during upload.';
        reject(new ApiError(fallbackMsg, xhr.status));
      }
    };

    xhr.onabort = () => reject(new ApiError('Upload cancelled by customer.', 0, 'UPLOAD_CANCELLED'));
    xhr.onerror = () => reject(new ApiError('Network error while uploading documents.', 0));

    const form = new FormData();
    files.forEach((f) => form.append('files', f));
    if (Object.keys(passwords).length > 0) {
      form.append('passwords_json', JSON.stringify(passwords));
    }
    xhr.send(form);
  });

  return { promise, abort: () => xhr.abort() };
}

export async function fetchProtectedImageBlobUrl(
  sessionId: string,
  jobId: string,
  pageId: number,
  version: 'adjusted' | 'original',
  signal?: AbortSignal,
): Promise<string> {
  const res = await fetch(
    `/api/documents/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/preview?version=${version}&t=${Date.now()}`,
    { headers: { 'X-Kiosk-Session': sessionId }, signal },
  );
  if (!res.ok) await parseError(res);
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}

export async function updateJobPages(
  sessionId: string,
  jobId: string,
  payload: {
    selected_page_ids: number[];
    ordered_page_ids?: number[];
    use_adjusted_version?: boolean;
    blank_pages_confirmed?: boolean;
  },
): Promise<PrintJob> {
  const res = await fetch(`/api/documents/jobs/${encodeURIComponent(jobId)}/pages`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function rotateJobPage(
  sessionId: string,
  jobId: string,
  pageId: number,
  deltaDegrees: 90 | -90 | 180 | 270 = 90,
): Promise<PrintJob> {
  const res = await fetch(`/api/documents/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/rotate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ delta_degrees: deltaDegrees }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function fetchFinalPreviewPdfBlobUrl(sessionId: string, jobId: string): Promise<string> {
  const res = await fetch(`/api/documents/jobs/${encodeURIComponent(jobId)}/final-preview.pdf?t=${Date.now()}`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}

// --- Stage 1 OpenCV Document Processing APIs ---

export async function fetchCvJobState(
  sessionId: string,
  jobId: string,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function cropCvPage(
  sessionId: string,
  jobId: string,
  pageId: number,
  payload: {
    auto?: boolean;
    corners_norm?: number[][];
    perspective_correction?: boolean;
    paper_size?: PaperTargetSize;
    custom_width_mm?: number;
    custom_height_mm?: number;
  },
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/crop`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function processCvPage(
  sessionId: string,
  jobId: string,
  pageId: number,
  payload: {
    processing_mode?: 'original' | 'ai';
    edge_detection?: boolean;
    auto_crop?: boolean;
    perspective_correction?: boolean;
    manual_crop?: boolean;
    corners_norm?: number[][];
    rotation_deg?: number;
    paper_size?: PaperTargetSize;
    custom_width_mm?: number | null;
    custom_height_mm?: number | null;
    enhancement_enabled?: boolean;
    enhancement?: {
      enabled?: boolean;
      mode?: CvEnhancementMode;
      brightness?: number;
      contrast?: number;
      sharpness?: number;
      denoise?: boolean;
      grayscale?: boolean;
      document_clarity?: boolean;
      clahe?: boolean;
      sharpen?: boolean;
      normalize_background?: boolean;
    };
    apply_to_print?: boolean;
    preview_only?: boolean;
  },
  signal?: AbortSignal,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/process`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify(payload),
    signal,
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function applyCvJob(
  sessionId: string,
  jobId: string,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/apply`, {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function resetCvJob(
  sessionId: string,
  jobId: string,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/reset`, {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function enhanceCvPage(
  sessionId: string,
  jobId: string,
  pageId: number,
  payload: {
    enabled?: boolean;
    mode: CvEnhancementMode;
    brightness: number;
    contrast: number;
    sharpness?: number;
    denoise: boolean;
    grayscale?: boolean;
    document_clarity?: boolean;
    clahe?: boolean;
    sharpen?: boolean;
    normalize_background?: boolean;
  },
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/enhance`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function resetCvPage(
  sessionId: string,
  jobId: string,
  pageId: number,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/reset`, {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function rotateCvPage(
  sessionId: string,
  jobId: string,
  pageId: number,
  deltaDegrees: number = 90,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/rotate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ delta_degrees: deltaDegrees }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function fetchCvPageImageBlobUrl(
  sessionId: string,
  jobId: string,
  pageId: number,
  kind: 'raw' | 'corners' | 'edges' | 'cropped' | 'enhanced' | 'opencv' | 'docres' | 'a4' | 'fitted' | 'original',
  options?: { display?: boolean; download?: boolean; signal?: AbortSignal },
): Promise<string> {
  const display = options?.display ?? true;
  const download = options?.download ?? false;
  const res = await fetch(
    `/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/image?kind=${kind}&display=${display ? 'true' : 'false'}&download=${download ? 'true' : 'false'}&t=${Date.now()}`,
    { headers: { 'X-Kiosk-Session': sessionId }, signal: options?.signal },
  );
  if (!res.ok) await parseError(res);
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}

export async function fetchDocResStatus(): Promise<DocResCapabilities> {
  const res = await fetch('/api/cv/docres/status');
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function runDocResStage2(
  sessionId: string,
  jobId: string,
  pageId: number,
  task: DocResTask,
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/docres`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ task }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function selectCvPreferredOutput(
  sessionId: string,
  jobId: string,
  pageId: number,
  choice: 'original' | 'opencv' | 'docres',
): Promise<{ job: PrintJob; state: CvJobState }> {
  const res = await fetch(`/api/cv/jobs/${encodeURIComponent(jobId)}/pages/${pageId}/select-output`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ choice }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function fetchCvFinalPrintPdfBlobUrl(
  sessionId: string,
  jobId: string,
  download: boolean = false,
): Promise<string> {
  const res = await fetch(
    `/api/cv/jobs/${encodeURIComponent(jobId)}/final-print.pdf?download=${download ? 'true' : 'false'}&t=${Date.now()}`,
    { headers: { 'X-Kiosk-Session': sessionId } },
  );
  if (!res.ok) await parseError(res);
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}

export async function savePrintSettings(
  sessionId: string,
  jobId: string,
  payload: {
    paper_size: string;
    color_mode: string;
    print_side: string;
    copies: number;
    scaling: string;
    orientation: string;
    page_selection_mode: string;
    custom_page_range?: string;
  },
): Promise<{ job: PrintJob; quote: PriceQuote }> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/settings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function initiatePayment(
  sessionId: string,
  jobId: string,
  method: 'upi_qr' | 'upi_id' | 'online' | 'test',
  idempotencyKey?: string,
): Promise<PaymentTransaction> {
  const res = await fetch(`/api/payments/jobs/${encodeURIComponent(jobId)}/initiate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ method, idempotency_key: idempotencyKey }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function getTransactionStatus(sessionId: string, txRef: string): Promise<PaymentTransaction> {
  const res = await fetch(`/api/payments/transactions/${encodeURIComponent(txRef)}`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function triggerTestPaymentOutcome(
  sessionId: string,
  txRef: string,
  outcome: 'success' | 'failed' | 'timeout',
): Promise<PaymentTransaction> {
  const res = await fetch(`/api/payments/transactions/${encodeURIComponent(txRef)}/test-action`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Kiosk-Session': sessionId },
    body: JSON.stringify({ outcome }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function submitPrintJob(sessionId: string, jobId: string): Promise<PrintJob> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/submit-print`, {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function pollJobStatus(sessionId: string, jobId: string): Promise<PrintJob> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/status`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function cancelJob(sessionId: string, jobId: string): Promise<PrintJob> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function listSessionJobs(sessionId: string): Promise<PrintJob[]> {
  const res = await fetch('/api/jobs/session-jobs', {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function fetchReceipt(sessionId: string, jobId: string): Promise<ReceiptData> {
  const res = await fetch(`/api/payments/jobs/${encodeURIComponent(jobId)}/receipt`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function downloadReceiptPdf(sessionId: string, jobId: string): Promise<void> {
  const res = await fetch(`/api/payments/jobs/${encodeURIComponent(jobId)}/receipt.pdf`, {
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `SmartPrint_Receipt_${jobId}.pdf`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function printReceiptOnPrinter(sessionId: string, jobId: string): Promise<void> {
  const res = await fetch(`/api/payments/jobs/${encodeURIComponent(jobId)}/print-receipt`, {
    method: 'POST',
    headers: { 'X-Kiosk-Session': sessionId },
  });
  if (!res.ok) await parseError(res);
}

// --- Admin API ---

export async function adminLogin(username: string, password: string) {
  const res = await fetch('/api/admin/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) await parseError(res);
  return res.json();
}

export async function adminFetch(path: string, token: string, init?: RequestInit) {
  const res = await fetch(`/api/admin${path}`, {
    ...init,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(init?.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) await parseError(res);
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('text/csv')) return res.text();
  return res.json();
}
