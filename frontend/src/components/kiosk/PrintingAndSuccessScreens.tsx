import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Download,
  ListOrdered,
  Loader2,
  Printer,
  RefreshCw,
  RotateCcw,
  Usb,
  XCircle,
} from 'lucide-react';
import {
  cancelJob,
  downloadReceiptPdf,
  fetchReceipt,
  pollJobStatus,
  printReceiptOnPrinter,
  submitPrintJob,
} from '../../api';
import type { JobLiveEvent, PrintJob, ReceiptData } from '../../types';
import { Button, Card, StatusBadge, ToastBanner } from '../ui/Primitives';

interface PrintingProgressScreenProps {
  sessionId: string;
  job: PrintJob;
  controllerOnline?: boolean;
  onJobUpdated: (job: PrintJob) => void;
  onCompleted: (job: PrintJob) => void;
  onFailed: (message: string, job: PrintJob) => void;
  onCancelled: () => void;
}

export const PrintingProgressScreen: React.FC<PrintingProgressScreenProps> = ({
  sessionId,
  job,
  controllerOnline = true,
  onJobUpdated,
  onCompleted,
  onFailed,
  onCancelled,
}) => {
  const [live, setLive] = useState<JobLiveEvent | null>(null);
  const [cancelling, setCancelling] = useState(false);

  // Trigger queue dispatch immediately on entry
  useEffect(() => {
    let cancelled = false;
    async function trigger() {
      try {
        const res = await submitPrintJob(sessionId, job.id);
        if (cancelled) return;
        onJobUpdated(res);
        if (res.status === 'completed') onCompleted(res);
        else if (res.status === 'failed') onFailed(res.failure_reason || 'Printing failed.', res);
      } catch (err) {
        if (!cancelled) {
          onFailed(err instanceof Error ? err.message : 'Unable to reach printer.', job);
        }
      }
    }
    void trigger();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.id]);

  // Subscribe to real-time SSE stream + fallback polling
  useEffect(() => {
    const es = new EventSource(
      `/api/events/jobs/${encodeURIComponent(job.id)}?session_id=${encodeURIComponent(sessionId)}`,
    );

    es.onmessage = (evt) => {
      try {
        const data = JSON.parse(evt.data) as JobLiveEvent;
        setLive(data);
        if (data.status === 'completed') {
          es.close();
          void pollJobStatus(sessionId, job.id).then((full) => {
            onJobUpdated(full);
            onCompleted(full);
          });
        } else if (data.status === 'failed') {
          es.close();
          void pollJobStatus(sessionId, job.id).then((full) => {
            onJobUpdated(full);
            onFailed(data.failure_reason || 'Printer reported an error.', full);
          });
        } else if (data.status === 'cancelled') {
          es.close();
          onCancelled();
        }
      } catch {
        // ignore parse error
      }
    };

    const fallbackPoll = window.setInterval(async () => {
      try {
        const latest = await pollJobStatus(sessionId, job.id);
        onJobUpdated(latest);
        if (latest.status === 'completed') {
          window.clearInterval(fallbackPoll);
          es.close();
          onCompleted(latest);
        } else if (latest.status === 'failed') {
          window.clearInterval(fallbackPoll);
          es.close();
          onFailed(latest.failure_reason || 'Printer error.', latest);
        }
      } catch (err: any) {
        if (err?.status === 401 || err?.status === 404) {
          window.clearInterval(fallbackPoll);
          es.close();
        }
      }
    }, 4500);

    return () => {
      es.close();
      window.clearInterval(fallbackPoll);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.id, sessionId]);

  const status = live?.status || job.status;
  const printerStatus = live?.printer_status || job.printer_status;
  const queuePos = live?.queue_position ?? job.queue_position;
  const jobsAhead = live?.jobs_ahead ?? job.jobs_ahead ?? 0;
  const estWait = live?.estimated_wait_seconds ?? job.estimated_wait_seconds ?? 0;
  const updatedAt = live?.updated_at || job.updated_at;

  const handleCancelBeforePrint = async () => {
    setCancelling(true);
    try {
      await cancelJob(sessionId, job.id);
      onCancelled();
    } catch {
      setCancelling(false);
    }
  };

  const timeline = [
    { label: 'Payment Verified', done: (live?.payment_status || job.payment_status) === 'paid' },
    { label: 'Waiting in Centralized Queue', done: ['queued', 'printing', 'completed'].includes(status) },
    { label: 'Printing on Physical Printer', done: ['printing', 'completed'].includes(status) },
    {
      label: printerStatus === 'status_unknown' ? 'Status Unknown (Check Tray)' : 'Completed',
      done: status === 'completed',
    },
  ];

  return (
    <div className="mx-auto max-w-xl space-y-5 animate-fade-slide">
      <Card padding="lg" className="space-y-5 text-center">
        <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-blue-50 text-blue-600">
          <Loader2 className="h-8 w-8 animate-spin" />
        </div>

        <div>
          <div className="flex items-center justify-center gap-2">
            <StatusBadge status={status} />
            <StatusBadge status={job.source_mode} dot={false} />
          </div>
          <h2 className="mt-3 text-xl font-extrabold text-slate-900 sm:text-2xl">
            {status === 'queued'
              ? 'Waiting in Print Queue'
              : status === 'printing'
                ? 'Printing Your Document...'
                : 'Preparing Print Job'}
          </h2>
          <p className="mt-1 font-mono text-xs text-slate-500">Job ID: {job.id}</p>
        </div>

        {/* Live Queue Position Panel */}
        {queuePos !== null && queuePos !== undefined && (
          <div className="grid grid-cols-3 gap-2 rounded-2xl border border-slate-200 bg-slate-50 p-3.5 text-center">
            <div>
              <p className="flex items-center justify-center gap-1 text-[11px] font-bold uppercase text-slate-500">
                <ListOrdered className="h-3.5 w-3.5 text-blue-600" /> Position
              </p>
              <p className="mt-1 text-xl font-extrabold tabular-nums text-slate-900">#{queuePos}</p>
            </div>
            <div>
              <p className="text-[11px] font-bold uppercase text-slate-500">Ahead</p>
              <p className="mt-1 text-xl font-extrabold tabular-nums text-slate-900">{jobsAhead}</p>
            </div>
            <div>
              <p className="flex items-center justify-center gap-1 text-[11px] font-bold uppercase text-slate-500">
                <Clock className="h-3.5 w-3.5 text-blue-600" /> Est. Wait
              </p>
              <p className="mt-1 text-xl font-extrabold tabular-nums text-slate-900">~{estWait}s</p>
            </div>
            <p className="col-span-3 text-[11px] text-slate-500">
              Wait time is an estimate based on active pages ahead, not a guarantee.
            </p>
          </div>
        )}

        {/* Timeline */}
        <div className="space-y-2 text-left">
          {timeline.map((step) => (
            <div
              key={step.label}
              className="flex items-center gap-3 rounded-xl border border-slate-100 bg-slate-50/70 px-4 py-2.5"
            >
              {step.done ? (
                <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />
              ) : (
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-blue-500" />
              )}
              <span className={`text-sm font-semibold ${step.done ? 'text-slate-900' : 'text-slate-500'}`}>
                {step.label}
              </span>
            </div>
          ))}
        </div>

        <p className="text-[11px] text-slate-400">
          Last updated: {updatedAt ? new Date(updatedAt).toLocaleTimeString() : 'Live'}
        </p>

        {status === 'queued' && (
          <Button
            variant="danger"
            size="sm"
            disabled={cancelling}
            onClick={() => void handleCancelBeforePrint()}
          >
            <XCircle className="h-4 w-4" />
            <span>{cancelling ? 'Cancelling...' : 'Cancel Job Before Printing'}</span>
          </Button>
        )}

        {!controllerOnline && status === 'queued' && (
          <ToastBanner
            type="warning"
            title={`Waiting for Kiosk ${job.kiosk_id} Controller`}
            message="Your payment is verified and your job is safely stored in the centralized queue. Printing will begin automatically as soon as the kiosk controller reconnects."
          />
        )}

        {printerStatus === 'status_unknown' && (
          <div className="space-y-3 text-left">
            <ToastBanner
              type="warning"
              title="Spooler Dispatched — Status Unknown"
              message="The OS spooler sent the job to the printer driver without final paper-exit confirmation. Please check the output tray."
            />
            <Button
              variant="primary"
              size="lg"
              className="w-full"
              onClick={() => onCompleted(job)}
            >
              View Digital Receipt & QR →
            </Button>
          </div>
        )}
      </Card>
    </div>
  );
};

interface SuccessScreenProps {
  sessionId: string;
  job: PrintJob;
  onFinishSession: () => void;
  onGoUsbEject?: () => void;
}

export const SuccessScreen: React.FC<SuccessScreenProps> = ({
  sessionId,
  job,
  onFinishSession,
  onGoUsbEject,
}) => {
  const [receipt, setReceipt] = useState<ReceiptData | null>(null);
  const [receiptPrintNote, setReceiptPrintNote] = useState<string | null>(null);

  useEffect(() => {
    void fetchReceipt(sessionId, job.id).then(setReceipt).catch(() => null);
  }, [sessionId, job.id]);

  const handlePrintReceipt = async () => {
    try {
      await printReceiptOnPrinter(sessionId, job.id);
      setReceiptPrintNote('Receipt sent to printer.');
    } catch (err) {
      setReceiptPrintNote(err instanceof Error ? err.message : 'Unable to print receipt.');
    }
  };

  return (
    <div className="mx-auto max-w-2xl space-y-5 animate-fade-slide">
      <Card padding="lg" className="border-emerald-200 text-center space-y-5">
        <div className="mx-auto flex h-16 w-16 items-center justify-center rounded-full bg-emerald-100 text-emerald-600">
          <CheckCircle2 className="h-10 w-10" />
        </div>
        <div>
          <h2 className="text-2xl font-extrabold text-slate-900">Print Job Completed!</h2>
          <p className="mt-1 text-sm text-slate-600">
            Collect your pages from the printer output tray. Your temporary files are automatically deleted.
          </p>
        </div>

        {receipt && (
          <div className="grid grid-cols-1 items-center gap-5 rounded-2xl border border-slate-200 bg-slate-50 p-5 text-left sm:grid-cols-3">
            <div className="space-y-1.5 text-sm sm:col-span-2">
              <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">Digital Receipt</p>
              <p>
                <strong>Job ID:</strong> <span className="font-mono text-xs">{receipt.print_job_id}</span>
              </p>
              <p>
                <strong>Payment Ref:</strong> <span className="font-mono text-xs">{receipt.transaction_ref}</span>
              </p>
              <p>
                <strong>Details:</strong> {receipt.pages} page(s) × {receipt.copies} •{' '}
                {receipt.color_mode === 'bw' ? 'B&W' : 'Color'} • {receipt.paper_size}
              </p>
              <p>
                <strong>Amount Paid:</strong> {receipt.currency_symbol}
                {receipt.amount_paid} ({receipt.payment_status.toUpperCase()})
              </p>
            </div>
            <div className="flex flex-col items-center">
              <img
                src={`data:image/png;base64,${receipt.qr_image_base64}`}
                alt="Receipt QR"
                className="h-28 w-28 rounded-xl border border-slate-200 bg-white p-1"
              />
              <span className="mt-1 text-[10px] text-slate-500">Privacy-safe receipt QR</span>
            </div>
          </div>
        )}

        <div className="flex flex-wrap justify-center gap-2.5">
          <Button variant="outline" onClick={() => void downloadReceiptPdf(sessionId, job.id)}>
            <Download className="h-4 w-4 text-blue-600" />
            <span>Download PDF Receipt</span>
          </Button>
          <Button variant="outline" onClick={() => void handlePrintReceipt()}>
            <Printer className="h-4 w-4 text-blue-600" />
            <span>Print Receipt</span>
          </Button>
          {job.source_mode === 'usb' && onGoUsbEject && (
            <Button variant="secondary" onClick={onGoUsbEject}>
              <Usb className="h-4 w-4" />
              <span>Safe Eject USB</span>
            </Button>
          )}
          <Button variant="primary" onClick={onFinishSession}>
            <RotateCcw className="h-4 w-4" />
            <span>Finish & Clear Session</span>
          </Button>
        </div>

        {receiptPrintNote && <p className="text-xs font-medium text-slate-600">{receiptPrintNote}</p>}
      </Card>
    </div>
  );
};

interface ErrorScreenProps {
  message: string;
  canRetryPrint: boolean;
  onRetryPrint: () => void;
  onResetSession: () => void;
}

export const ErrorRetryScreen: React.FC<ErrorScreenProps> = ({
  message,
  canRetryPrint,
  onRetryPrint,
  onResetSession,
}) => {
  return (
    <div className="mx-auto max-w-lg animate-fade-slide">
      <Card padding="lg" className="border-rose-200 text-center space-y-4">
        <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-rose-50 text-rose-600">
          <AlertTriangle className="h-8 w-8" />
        </div>
        <h2 className="text-xl font-extrabold text-slate-900">Something Went Wrong</h2>
        <p className="text-sm text-slate-600">{message}</p>
        <div className="flex flex-wrap justify-center gap-3 pt-2">
          {canRetryPrint && (
            <Button onClick={onRetryPrint}>
              <RefreshCw className="h-4 w-4" />
              <span>Retry Print (No Extra Charge)</span>
            </Button>
          )}
          <Button variant="outline" onClick={onResetSession}>
            Start Over
          </Button>
        </div>
      </Card>
    </div>
  );
};
