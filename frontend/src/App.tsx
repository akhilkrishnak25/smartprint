import React, { useCallback, useEffect, useState } from 'react';
import { Clock, Maximize2, Printer, RotateCcw } from 'lucide-react';
import { createKioskSession, fetchKioskConfig, resetKioskSession } from './api';
import type { LanguageCode } from './i18n';
import type { KioskConfig, KioskScreen, PriceQuote, PrintJob } from './types';
import { useKioskGuard } from './hooks/useKioskGuard';
import { Button } from './components/ui/Primitives';
import { WelcomeScreen } from './components/kiosk/WelcomeScreen';
import { UsbBrowserScreen } from './components/kiosk/UsbBrowserScreen';
import { ProcessingScreen } from './components/kiosk/ProcessingScreen';
import { PreviewScreen } from './components/kiosk/PreviewScreen';
import { SettingsScreen } from './components/kiosk/SettingsScreen';
import { CostSummaryScreen, PaymentScreen } from './components/kiosk/SummaryAndPaymentScreens';
import {
  ErrorRetryScreen,
  PrintingProgressScreen,
  SuccessScreen,
} from './components/kiosk/PrintingAndSuccessScreens';
import { MobileApp } from './components/mobile/MobileApp';
import { AdminPortal } from './components/admin/AdminPortal';

const USB_STEP_LABELS: Array<{ key: KioskScreen[]; label: string }> = [
  { key: ['welcome'], label: 'Home' },
  { key: ['usb_browser', 'processing'], label: 'Select USB Files' },
  { key: ['preview'], label: 'Preview' },
  { key: ['settings', 'summary'], label: 'Settings & Cost' },
  { key: ['payment'], label: 'Pay' },
  { key: ['printing', 'success'], label: 'Print & Eject' },
];

export const KioskFlow: React.FC = () => {
  const [config, setConfig] = useState<KioskConfig | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [lang, setLang] = useState<LanguageCode>('en');
  const [screen, setScreen] = useState<KioskScreen>('welcome');
  const [job, setJob] = useState<PrintJob | null>(null);
  const [quote, setQuote] = useState<PriceQuote | null>(null);
  const [errorMsg, setErrorMsg] = useState<string>('An unexpected error occurred.');
  const [loadError, setLoadError] = useState<string | null>(null);

  const initFreshSession = useCallback(async () => {
    try {
      const kioskParam = new URLSearchParams(window.location.search).get('kiosk') || undefined;
      const cfg = await fetchKioskConfig(kioskParam);
      const sess = await createKioskSession('usb', cfg.kiosk_id);
      setConfig(cfg);
      setLang((cfg.default_language as LanguageCode) || 'en');
      setSessionId(sess.session_id);
      setLoadError(null);
    } catch {
      setLoadError('Unable to connect to the printing kiosk service. Please wait or notify staff.');
    }
  }, []);

  useEffect(() => {
    void initFreshSession();
  }, [initFreshSession]);

  // Auto-retry if initial load hit a brief server restart
  useEffect(() => {
    if (!loadError) return;
    const retryTimer = window.setInterval(() => {
      void initFreshSession();
    }, 3000);
    return () => window.clearInterval(retryTimer);
  }, [loadError, initFreshSession]);

  useEffect(() => {
    if (screen !== 'welcome') return;
    const kioskParam = new URLSearchParams(window.location.search).get('kiosk') || undefined;
    const timer = window.setInterval(async () => {
      try {
        const cfg = await fetchKioskConfig(kioskParam);
        setConfig(cfg);
      } catch {
        // ignore transient refresh failure
      }
    }, 10000);
    return () => window.clearInterval(timer);
  }, [screen]);

  const handleFullReset = useCallback(async () => {
    if (sessionId) {
      await resetKioskSession(sessionId).catch(() => null);
    }
    setJob(null);
    setQuote(null);
    setErrorMsg('');
    setScreen('welcome');
    await initFreshSession();
  }, [sessionId, initFreshSession]);

  const { secondsLeft } = useKioskGuard({
    enabled: true,
    timeoutSeconds: config?.session_timeout_seconds || 180,
    hasActiveWork: screen !== 'welcome',
    onTimeoutReset: () => void handleFullReset(),
  });

  const enterFullscreen = () => {
    if (!document.fullscreenElement) {
      void document.documentElement.requestFullscreen().catch(() => null);
    } else {
      void document.exitFullscreen().catch(() => null);
    }
  };

  if (loadError) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
        <div className="max-w-md rounded-2xl border border-rose-200 bg-white p-8 text-center shadow-sm">
          <h1 className="text-xl font-bold text-slate-900">Kiosk Service Unavailable</h1>
          <p className="mt-2 text-sm text-slate-600">{loadError}</p>
          <Button className="mt-5" onClick={() => void initFreshSession()}>
            Retry Connection
          </Button>
        </div>
      </div>
    );
  }

  if (!config || !sessionId) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-500">
        Initializing SmartPrint Kiosk...
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col bg-slate-50">
      {/* Top Kiosk Bar (zero admin links exposed to customers) */}
      <header className="border-b border-slate-200/90 bg-white px-5 py-3 shadow-2xs">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-blue-600 text-white shadow-xs">
              <Printer className="h-5 w-5" />
            </div>
            <div>
              <p className="text-base font-extrabold text-slate-900 leading-tight">{config.kiosk_title}</p>
              <p className="text-[11px] font-medium text-slate-500">
                {config.kiosk_id} • {config.kiosk_location}
              </p>
            </div>
          </div>

          {screen !== 'welcome' && (
            <nav className="hidden items-center gap-1.5 lg:flex" aria-label="USB Workflow steps">
              {USB_STEP_LABELS.map((step, i) => {
                const active = step.key.includes(screen);
                return (
                  <div
                    key={step.label}
                    className={`flex items-center gap-1 rounded-full px-3 py-1 text-xs font-bold ${
                      active ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-500'
                    }`}
                  >
                    <span>{i + 1}.</span>
                    <span>{step.label}</span>
                  </div>
                );
              })}
            </nav>
          )}

          <div className="flex items-center gap-2">
            {screen !== 'welcome' && (
              <>
                <span className="inline-flex items-center gap-1.5 rounded-xl bg-slate-100 px-3 py-2 text-xs font-bold tabular-nums text-slate-700">
                  <Clock className="h-3.5 w-3.5 text-blue-600" />
                  <span>Reset in {secondsLeft}s</span>
                </span>
                <Button variant="danger" size="sm" onClick={() => void handleFullReset()}>
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>Cancel Session</span>
                </Button>
              </>
            )}
            <button
              type="button"
              onClick={enterFullscreen}
              title="Toggle Fullscreen"
              className="rounded-xl border border-slate-200 p-2 text-slate-500 hover:bg-slate-100"
            >
              <Maximize2 className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      <main className="flex-1 px-4 py-6 sm:px-6">
        {screen === 'welcome' && (
          <WelcomeScreen
            config={config}
            lang={lang}
            onChangeLang={setLang}
            onStartUsbMode={() => setScreen('usb_browser')}
          />
        )}

        {screen === 'usb_browser' && (
          <UsbBrowserScreen
            config={config}
            sessionId={sessionId}
            onBack={() => setScreen('welcome')}
            onProcessingStarted={() => setScreen('processing')}
            onJobReady={(readyJob) => {
              setJob(readyJob);
              setScreen('preview');
            }}
          />
        )}

        {screen === 'processing' && <ProcessingScreen />}

        {screen === 'preview' && job && (
          <PreviewScreen
            sessionId={sessionId}
            job={job}
            onJobUpdated={setJob}
            onBack={() => setScreen('usb_browser')}
            onContinue={() => setScreen('settings')}
          />
        )}

        {screen === 'settings' && job && (
          <SettingsScreen
            config={config}
            sessionId={sessionId}
            job={job}
            onBack={() => setScreen('preview')}
            onQuoteReady={(updatedJob, nextQuote) => {
              setJob(updatedJob);
              setQuote(nextQuote);
              setScreen('summary');
            }}
          />
        )}

        {screen === 'summary' && job && quote && (
          <CostSummaryScreen
            quote={quote}
            job={job}
            onBack={() => setScreen('settings')}
            onProceedToPayment={() => setScreen('payment')}
          />
        )}

        {screen === 'payment' && job && (
          <PaymentScreen
            sessionId={sessionId}
            job={job}
            currencySymbol={config.currency_symbol}
            onBack={() => setScreen('summary')}
            onPaymentVerified={() => {
              setJob((prev) => (prev ? { ...prev, payment_status: 'paid', status: 'payment_successful' } : prev));
              setScreen('printing');
            }}
          />
        )}

        {screen === 'printing' && job && (
          <PrintingProgressScreen
            sessionId={sessionId}
            job={job}
            controllerOnline={config.controller_online}
            onJobUpdated={setJob}
            onCompleted={(doneJob) => {
              setJob(doneJob);
              setScreen('success');
            }}
            onFailed={(msg, failedJob) => {
              setJob(failedJob);
              setErrorMsg(msg);
              setScreen('error');
            }}
            onCancelled={() => void handleFullReset()}
          />
        )}

        {screen === 'success' && job && (
          <SuccessScreen
            sessionId={sessionId}
            job={job}
            onGoUsbEject={() => setScreen('usb_browser')}
            onFinishSession={() => void handleFullReset()}
          />
        )}

        {screen === 'error' && (
          <ErrorRetryScreen
            message={errorMsg}
            canRetryPrint={Boolean(job && job.payment_status === 'paid')}
            onRetryPrint={() => setScreen('printing')}
            onResetSession={() => void handleFullReset()}
          />
        )}
      </main>
    </div>
  );
};

export function App() {
  const path = window.location.pathname;
  if (path.toLowerCase().startsWith('/admin')) return <AdminPortal />;
  if (path.startsWith('/m')) return <MobileApp />;
  return <KioskFlow />;
}

export default App;
