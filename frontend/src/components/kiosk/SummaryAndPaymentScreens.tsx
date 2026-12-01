import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  CheckCircle2,
  CreditCard,
  FlaskConical,
  QrCode,
  Receipt,
  RefreshCw,
  XCircle,
} from 'lucide-react';
import {
  getTransactionStatus,
  initiatePayment,
  triggerTestPaymentOutcome,
} from '../../api';
import type { PaymentTransaction, PriceQuote, PrintJob } from '../../types';
import { Button, Card, ToastBanner } from '../ui/Primitives';

interface SummaryScreenProps {
  quote: PriceQuote;
  job: PrintJob;
  onBack: () => void;
  onProceedToPayment: () => void;
}

export const CostSummaryScreen: React.FC<SummaryScreenProps> = ({
  quote,
  job,
  onBack,
  onProceedToPayment,
}) => {
  return (
    <div className="mx-auto max-w-2xl space-y-5 pb-24 sm:pb-6 animate-fade-slide">
      <div className="flex items-center justify-between gap-2">
        <Button variant="outline" size="sm" onClick={onBack}>
          <ArrowLeft className="h-4 w-4" />
          <span>Settings</span>
        </Button>
        <div className="flex items-center gap-2 text-lg font-extrabold text-slate-900 sm:text-xl">
          <Receipt className="h-5 w-5 text-blue-600" />
          <span>Price Breakdown</span>
        </div>
        <div className="w-16" />
      </div>

      <Card padding="lg" className="space-y-5">
        <div className="grid grid-cols-2 gap-3 border-b border-slate-100 pb-4 text-sm">
          <div>
            <p className="text-xs text-slate-500">Document</p>
            <p className="truncate font-bold text-slate-900">{quote.document_name}</p>
          </div>
          <div>
            <p className="text-xs text-slate-500">Job ID</p>
            <p className="font-mono text-xs font-semibold text-slate-700">{job.id}</p>
          </div>
          <div>
            <p className="text-xs text-slate-500">Pages × Copies</p>
            <p className="font-semibold tabular-nums text-slate-900">
              {quote.printable_pages} page(s) × {quote.copies}
            </p>
          </div>
          <div>
            <p className="text-xs text-slate-500">Configuration</p>
            <p className="font-semibold text-slate-900">
              {quote.color_mode === 'bw' ? 'B&W' : 'Color'} • {quote.paper_size} •{' '}
              {quote.print_side === 'double' ? 'Double-sided' : 'Single-sided'}
            </p>
          </div>
        </div>

        <div className="space-y-2.5">
          {quote.breakdown_lines.map((line) => (
            <div key={line.label} className="flex items-center justify-between text-sm text-slate-700">
              <span>{line.label}</span>
              <span className="font-semibold tabular-nums">{line.value}</span>
            </div>
          ))}
        </div>

        <div className="flex items-center justify-between rounded-2xl bg-blue-50/90 px-5 py-4">
          <span className="text-sm font-bold text-slate-900 sm:text-base">Total Amount Payable</span>
          <span className="text-2xl font-extrabold tabular-nums text-blue-700 sm:text-3xl">
            {quote.currency_symbol}
            {quote.total_cost}
          </span>
        </div>

        <div className="hidden sm:block">
          <Button variant="primary" size="touch" className="w-full" onClick={onProceedToPayment}>
            Proceed to Payment ({quote.currency_symbol}
            {quote.total_cost})
          </Button>
        </div>
      </Card>

      <div className="fixed inset-x-0 bottom-0 z-30 border-t border-slate-200 bg-white/95 p-3 backdrop-blur-md sm:hidden">
        <Button variant="primary" size="touch" className="w-full" onClick={onProceedToPayment}>
          Pay {quote.currency_symbol}
          {quote.total_cost} →
        </Button>
      </div>
    </div>
  );
};

interface PaymentScreenProps {
  sessionId: string;
  job: PrintJob;
  currencySymbol: string;
  onBack: () => void;
  onPaymentVerified: () => void;
}

export const PaymentScreen: React.FC<PaymentScreenProps> = ({
  sessionId,
  job,
  currencySymbol,
  onBack,
  onPaymentVerified,
}) => {
  const [method, setMethod] = useState<'upi_qr' | 'upi_id' | 'online'>('upi_qr');
  const [tx, setTx] = useState<PaymentTransaction | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const startTx = async (selectedMethod: 'upi_qr' | 'upi_id' | 'online') => {
    setLoading(true);
    setError(null);
    try {
      const created = await initiatePayment(sessionId, job.id, selectedMethod);
      setTx(created);
      if (created.status === 'verified') {
        onPaymentVerified();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to start payment.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void startTx(method);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.id]);

  useEffect(() => {
    if (!tx || tx.status !== 'pending') return;
    const timer = window.setInterval(async () => {
      try {
        const latest = await getTransactionStatus(sessionId, tx.transaction_ref);
        setTx(latest);
        if (latest.status === 'verified') {
          window.clearInterval(timer);
          onPaymentVerified();
        }
      } catch {
        // ignore transient polling error
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [tx, sessionId, onPaymentVerified]);

  const handleTestOutcome = async (outcome: 'success' | 'failed' | 'timeout') => {
    if (!tx) return;
    setLoading(true);
    setError(null);
    try {
      const updated = await triggerTestPaymentOutcome(sessionId, tx.transaction_ref, outcome);
      setTx(updated);
      if (updated.status === 'verified') {
        onPaymentVerified();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Test payment action failed.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="mx-auto max-w-2xl space-y-4 animate-fade-slide">
      <div className="flex items-center justify-between gap-2">
        <Button variant="outline" size="sm" onClick={onBack} disabled={tx?.status === 'verified'}>
          <ArrowLeft className="h-4 w-4" />
          <span>Back</span>
        </Button>
        <h2 className="text-lg font-extrabold text-slate-900 sm:text-xl">Complete Payment</h2>
        <div className="w-16" />
      </div>

      {tx?.mode === 'test' && (
        <div className="flex items-start gap-3 rounded-2xl border border-amber-300 bg-amber-50 p-4 text-amber-950">
          <FlaskConical className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" />
          <div className="text-xs sm:text-sm">
            <p className="font-extrabold">TEST PAYMENT MODE ACTIVE</p>
            <p>
              No real charge occurs. Print jobs enter the centralized queue only after backend payment
              verification.
            </p>
          </div>
        </div>
      )}

      <Card padding="md" className="space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-wider text-slate-500">Amount Due</p>
            <p className="text-3xl font-extrabold tabular-nums text-blue-700">
              {currencySymbol}
              {job.total_cost}
            </p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {[
              { id: 'upi_qr', label: 'UPI QR', icon: QrCode },
              { id: 'upi_id', label: 'UPI App', icon: CreditCard },
              { id: 'online', label: 'Online', icon: CreditCard },
            ].map((m) => {
              const Icon = m.icon;
              return (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => {
                    const next = m.id as 'upi_qr' | 'upi_id' | 'online';
                    setMethod(next);
                    void startTx(next);
                  }}
                  className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-bold ${
                    method === m.id ? 'border-blue-600 bg-blue-50 text-blue-700' : 'border-slate-200 text-slate-600'
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  <span>{m.label}</span>
                </button>
              );
            })}
          </div>
        </div>

        {error && <ToastBanner type="error" message={error} />}

        {tx && (tx.status === 'failed' || tx.status === 'expired') && (
          <div className="space-y-4 py-6 text-center">
            <XCircle className="mx-auto h-12 w-12 text-rose-500" />
            <h3 className="text-lg font-bold text-slate-900">
              {tx.status === 'expired' ? 'Payment Timed Out' : 'Payment Failed'}
            </h3>
            <p className="text-sm text-slate-600">{tx.failure_reason || 'Please try again.'}</p>
            <Button onClick={() => void startTx(method)}>
              <RefreshCw className="h-4 w-4" />
              <span>Retry Payment</span>
            </Button>
          </div>
        )}

        {tx && tx.status === 'pending' && (
          <div className="flex flex-col items-center gap-4 py-2 text-center">
            {tx.qr_image_base64 && (
              <div className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-2xs">
                <img
                  src={`data:image/png;base64,${tx.qr_image_base64}`}
                  alt="UPI Payment QR"
                  className="h-48 w-48 sm:h-52 sm:w-52"
                />
              </div>
            )}
            <p className="text-xs font-semibold text-slate-700 sm:text-sm">
              Ref: <span className="font-mono">{tx.transaction_ref}</span>
            </p>

            {tx.mode === 'test' && (
              <div className="flex w-full flex-col gap-2 border-t border-slate-100 pt-4 sm:flex-row sm:justify-center">
                <Button variant="success" disabled={loading} onClick={() => void handleTestOutcome('success')}>
                  <CheckCircle2 className="h-4 w-4" />
                  <span>Verify Payment (Test)</span>
                </Button>
                <Button variant="danger" disabled={loading} onClick={() => void handleTestOutcome('failed')}>
                  Simulate Failure
                </Button>
                <Button variant="outline" disabled={loading} onClick={() => void handleTestOutcome('timeout')}>
                  Simulate Timeout
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>
    </div>
  );
};
