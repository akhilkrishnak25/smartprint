import React, { useEffect, useState } from 'react';
import {
  ArrowUp,
  BarChart3,
  CreditCard,
  DollarSign,
  Download,
  FileText,
  KeyRound,
  LayoutDashboard,
  ListOrdered,
  Lock,
  LogOut,
  Pause,
  Play,
  Plus,
  Printer,
  QrCode,
  RefreshCw,
  RotateCcw,
  Server,
  Settings,
  ShieldAlert,
  Smartphone,
  Usb,
  XCircle,
} from 'lucide-react';
import { adminFetch, adminLogin } from '../../api';
import type { AdminAiMetrics, PrintJob } from '../../types';
import { Button, Card, Modal, StatusBadge, ToastBanner } from '../ui/Primitives';

type AdminTab =
  | 'overview'
  | 'kiosks'
  | 'queue'
  | 'jobs'
  | 'pricing'
  | 'printers'
  | 'transactions'
  | 'reports'
  | 'settings';

const ADMIN_TOKEN_KEY = 'smartprint_admin_token';

export const AdminPortal: React.FC = () => {
  const [token, setToken] = useState<string | null>(() => sessionStorage.getItem(ADMIN_TOKEN_KEY));
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [loginError, setLoginError] = useState<string | null>(null);
  const [tab, setTab] = useState<AdminTab>('overview');
  const [notice, setNotice] = useState<{ type: 'info' | 'success' | 'error'; msg: string } | null>(null);

  const [overview, setOverview] = useState<any>(null);
  const [aiMetrics, setAiMetrics] = useState<AdminAiMetrics | null>(null);
  const [kiosks, setKiosks] = useState<any[]>([]);
  const [newKioskId, setNewKioskId] = useState('');
  const [newKioskName, setNewKioskName] = useState('');
  const [newKioskLocation, setNewKioskLocation] = useState('');
  const [issuedTokenInfo, setIssuedTokenInfo] = useState<{ kiosk_id: string; device_token: string } | null>(null);
  const [queueData, setQueueData] = useState<{ queue_paused: boolean; items: any[] } | null>(null);
  const [queueFilterStatus, setQueueFilterStatus] = useState('');
  const [queueFilterSource, setQueueFilterSource] = useState('');
  const [pricing, setPricing] = useState<any>(null);
  const [printerData, setPrinterData] = useState<any>(null);
  const [jobs, setJobs] = useState<PrintJob[]>([]);
  const [jobSearch, setJobSearch] = useState('');
  const [jobStatusFilter, setJobStatusFilter] = useState('');
  const [jobSourceFilter, setJobSourceFilter] = useState('');
  const [jobDateFrom, setJobDateFrom] = useState('');
  const [transactions, setTransactions] = useState<any[]>([]);
  const [reports, setReports] = useState<any>(null);
  const [sysSettings, setSysSettings] = useState<any>(null);
  const [auditLogs, setAuditLogs] = useState<any[]>([]);

  const [curPw, setCurPw] = useState('');
  const [newPw, setNewPw] = useState('');

  const [refundJobId, setRefundJobId] = useState<string | null>(null);
  const [refundAmount, setRefundAmount] = useState('');
  const [refundReason, setRefundReason] = useState('');
  const [refundType, setRefundType] = useState<'refund' | 'credit'>('refund');

  const loadTab = async (activeTab: AdminTab, authToken: string) => {
    try {
      if (activeTab === 'overview') {
        const [ov, ai] = await Promise.all([
          adminFetch('/dashboard', authToken),
          adminFetch('/ai-metrics', authToken).catch(() => null),
        ]);
        setOverview(ov);
        if (ai) setAiMetrics(ai);
      } else if (activeTab === 'kiosks') {
        setKiosks(await adminFetch('/kiosks', authToken));
      } else if (activeTab === 'queue') {
        const p = new URLSearchParams();
        if (queueFilterStatus) p.set('status', queueFilterStatus);
        if (queueFilterSource) p.set('source_mode', queueFilterSource);
        setQueueData(await adminFetch(`/queue?${p.toString()}`, authToken));
      } else if (activeTab === 'jobs') {
        const p = new URLSearchParams();
        if (jobSearch) p.set('q', jobSearch);
        if (jobStatusFilter) p.set('status', jobStatusFilter);
        if (jobSourceFilter) p.set('source_mode', jobSourceFilter);
        if (jobDateFrom) p.set('date_from', jobDateFrom);
        setJobs(await adminFetch(`/jobs?${p.toString()}`, authToken));
      } else if (activeTab === 'pricing') {
        setPricing(await adminFetch('/pricing', authToken));
      } else if (activeTab === 'printers') {
        setPrinterData(await adminFetch('/printers', authToken));
      } else if (activeTab === 'transactions') {
        setTransactions(await adminFetch('/transactions', authToken));
      } else if (activeTab === 'reports') {
        setReports(await adminFetch('/reports', authToken));
      } else if (activeTab === 'settings') {
        const [s, logs] = await Promise.all([
          adminFetch('/settings', authToken),
          adminFetch('/audit-logs?limit=50', authToken),
        ]);
        setSysSettings(s);
        setAuditLogs(logs);
      }
    } catch (err: any) {
      if (err?.status === 401) {
        sessionStorage.removeItem(ADMIN_TOKEN_KEY);
        setToken(null);
      } else {
        setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Failed to load data.' });
      }
    }
  };

  useEffect(() => {
    if (token) {
      void loadTab(tab, token);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, tab]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginError(null);
    try {
      const res = await adminLogin(username, password);
      sessionStorage.setItem(ADMIN_TOKEN_KEY, res.access_token);
      setToken(res.access_token);
      setPassword('');
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : 'Invalid credentials.');
    }
  };

  const handleLogout = async () => {
    if (token) {
      await adminFetch('/logout', token, { method: 'POST' }).catch(() => null);
    }
    sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    setToken(null);
  };

  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-100 p-4">
        <Card padding="lg" className="w-full max-w-md shadow-xl">
          <form onSubmit={handleLogin} className="space-y-5">
            <div className="flex items-center gap-3">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-blue-600 text-white shadow-sm">
                <Lock className="h-6 w-6" />
              </div>
              <div>
                <h1 className="text-xl font-extrabold text-slate-900">SmartPrint Admin</h1>
                <p className="text-xs text-slate-500">Dual-Mode Kiosk & Queue Control</p>
              </div>
            </div>

            {loginError && <ToastBanner type="error" message={loginError} />}

            <div className="space-y-3.5">
              <div>
                <label className="block text-xs font-bold uppercase tracking-wider text-slate-600">
                  Username or Email
                </label>
                <input
                  type="text"
                  required
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  className="mt-1.5 w-full rounded-xl border border-slate-300 px-4 py-3 text-sm focus:border-blue-600 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs font-bold uppercase tracking-wider text-slate-600">
                  Password
                </label>
                <input
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="mt-1.5 w-full rounded-xl border border-slate-300 px-4 py-3 text-sm focus:border-blue-600 focus:outline-none"
                />
              </div>
            </div>

            <Button type="submit" size="lg" className="w-full">
              Sign In to Console
            </Button>
          </form>
        </Card>
      </div>
    );
  }

  const navItems: Array<{ id: AdminTab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
    { id: 'overview', label: 'Overview', icon: LayoutDashboard },
    { id: 'kiosks', label: 'Kiosks & QR', icon: Server },
    { id: 'queue', label: 'Print Queue', icon: ListOrdered },
    { id: 'jobs', label: 'All Jobs', icon: FileText },
    { id: 'pricing', label: 'Pricing', icon: DollarSign },
    { id: 'printers', label: 'Printer', icon: Printer },
    { id: 'transactions', label: 'Payments', icon: CreditCard },
    { id: 'reports', label: 'Reports', icon: BarChart3 },
    { id: 'settings', label: 'Settings', icon: Settings },
  ];

  const createNewKiosk = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const res = await adminFetch('/kiosks', token, {
        method: 'POST',
        body: JSON.stringify({ id: newKioskId, name: newKioskName, location: newKioskLocation }),
      });
      setNewKioskId('');
      setNewKioskName('');
      setNewKioskLocation('');
      setIssuedTokenInfo({ kiosk_id: res.id, device_token: res.device_token });
      setNotice({ type: 'success', msg: `Kiosk '${res.id}' registered.` });
      await loadTab('kiosks', token);
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Failed to create kiosk.' });
    }
  };

  const rotateToken = async (kioskId: string) => {
    const res = await adminFetch(`/kiosks/${encodeURIComponent(kioskId)}/rotate-token`, token, { method: 'POST' });
    setIssuedTokenInfo({ kiosk_id: res.kiosk_id, device_token: res.device_token });
    await loadTab('kiosks', token);
  };

  const toggleQueuePause = async () => {
    const paused = tab === 'queue' ? queueData?.queue_paused : overview?.queue_paused;
    await adminFetch(paused ? '/queue/resume' : '/queue/pause', token, { method: 'POST' });
    setNotice({ type: 'info', msg: paused ? 'Print queue resumed.' : 'Print queue paused.' });
    await loadTab(tab, token);
  };

  const boostPriority = async (jobId: string, priority: number) => {
    await adminFetch(`/jobs/${encodeURIComponent(jobId)}/priority`, token, {
      method: 'POST',
      body: JSON.stringify({ priority }),
    });
    setNotice({ type: 'success', msg: `Priority updated for ${jobId}.` });
    await loadTab('queue', token);
  };

  const retryJob = async (jobId: string) => {
    try {
      const res = await adminFetch(`/jobs/${encodeURIComponent(jobId)}/retry`, token, { method: 'POST' });
      setNotice({ type: 'success', msg: res.message });
      await loadTab(tab, token);
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Retry failed.' });
    }
  };

  const cancelJobAdmin = async (jobId: string) => {
    try {
      const res = await adminFetch(`/jobs/${encodeURIComponent(jobId)}/cancel`, token, { method: 'POST' });
      setNotice({ type: 'info', msg: res.message });
      await loadTab(tab, token);
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Cancel failed.' });
    }
  };

  const submitRefund = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!refundJobId) return;
    try {
      await adminFetch(`/jobs/${encodeURIComponent(refundJobId)}/refund`, token, {
        method: 'POST',
        body: JSON.stringify({ amount: refundAmount, reason: refundReason, record_type: refundType }),
      });
      setNotice({ type: 'success', msg: `${refundType.toUpperCase()} recorded for ${refundJobId}.` });
      setRefundJobId(null);
      setRefundAmount('');
      setRefundReason('');
      await loadTab(tab, token);
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Refund failed.' });
    }
  };

  const savePricing = async (e: React.FormEvent) => {
    e.preventDefault();
    const updated = await adminFetch('/pricing', token, { method: 'PUT', body: JSON.stringify(pricing) });
    setPricing(updated);
    setNotice({ type: 'success', msg: 'Pricing updated for both USB and Mobile modes.' });
  };

  const selectPrinter = async (printerName: string, supportsColor: boolean, supportsDuplex: boolean) => {
    await adminFetch('/printers/select', token, {
      method: 'PUT',
      body: JSON.stringify({ printer_name: printerName, supports_color: supportsColor, supports_duplex: supportsDuplex }),
    });
    setNotice({ type: 'success', msg: `Active printer set to '${printerName}'.` });
    await loadTab('printers', token);
  };

  const runTestPrint = async () => {
    try {
      const res = await adminFetch('/printers/test-print', token, { method: 'POST' });
      setNotice({ type: 'success', msg: `Test print sent to ${res.printer_name} (Spool #${res.spool_job_id}).` });
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Test print failed.' });
    }
  };

  const exportCsv = async () => {
    const csvText = await adminFetch('/reports/export.csv', token);
    const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'smartprint_jobs_report.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const saveSysSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    const updated = await adminFetch('/settings', token, { method: 'PUT', body: JSON.stringify(sysSettings) });
    setSysSettings(updated);
    setNotice({ type: 'success', msg: 'System settings saved.' });
  };

  const changePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await adminFetch('/change-password', token, {
        method: 'POST',
        body: JSON.stringify({ current_password: curPw, new_password: newPw }),
      });
      setCurPw('');
      setNewPw('');
      setNotice({ type: 'success', msg: 'Admin password updated.' });
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Password change failed.' });
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-slate-100/80 text-slate-900 select-text lg:flex-row">
      {/* Sidebar */}
      <aside className="flex w-full shrink-0 flex-col border-b border-slate-200 bg-white lg:w-64 lg:border-b-0 lg:border-r">
        <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-blue-600 text-white shadow-xs">
              <Printer className="h-5 w-5" />
            </div>
            <div>
              <p className="text-sm font-extrabold">SmartPrint Console</p>
              <p className="text-[11px] text-slate-500">Dual-Mode Admin</p>
            </div>
          </div>
          <button type="button" onClick={() => void handleLogout()} className="text-rose-600 lg:hidden">
            <LogOut className="h-5 w-5" />
          </button>
        </div>

        <nav className="flex gap-1 overflow-x-auto p-2.5 lg:flex-1 lg:flex-col lg:space-y-1">
          {navItems.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={`flex shrink-0 items-center gap-2.5 rounded-xl px-3.5 py-2.5 text-sm font-semibold transition ${
                  tab === item.id
                    ? 'bg-blue-50 text-blue-700'
                    : 'text-slate-600 hover:bg-slate-50 hover:text-slate-900'
                }`}
              >
                <Icon className="h-4 w-4" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="hidden border-t border-slate-100 p-3 lg:block">
          <Button variant="danger" size="md" className="w-full justify-start" onClick={() => void handleLogout()}>
            <LogOut className="h-4 w-4" />
            <span>Sign Out</span>
          </Button>
        </div>
      </aside>

      {/* Main Content */}
      <main className="flex-1 overflow-y-auto p-4 sm:p-6 lg:p-8 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-2xl font-extrabold capitalize text-slate-900">
              {tab === 'queue' ? 'Centralized Print Queue' : tab}
            </h1>
            <p className="text-xs text-slate-500">USB Touchscreen + Mobile QR Shared Platform</p>
          </div>
          <Button variant="outline" size="sm" onClick={() => void loadTab(tab, token)}>
            <RefreshCw className="h-3.5 w-3.5" />
            <span>Refresh</span>
          </Button>
        </div>

        {notice && (
          <ToastBanner type={notice.type} message={notice.msg} onDismiss={() => setNotice(null)} />
        )}

        {/* OVERVIEW */}
        {tab === 'overview' && overview && (
          <div className="space-y-5 animate-fade-slide">
            <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
              {[
                { label: "Today's Revenue", value: `${overview.currency_symbol}${overview.today_revenue}`, sub: `Total: ${overview.currency_symbol}${overview.total_revenue}` },
                { label: 'Total Print Jobs', value: overview.total_jobs, sub: `Today: ${overview.total_jobs_today}` },
                { label: 'Queue & Printing', value: `${overview.waiting_jobs} / ${overview.printing_jobs}`, sub: `Queue len: ${overview.queue_length}` },
                { label: 'Completed / Failed', value: `${overview.completed_jobs} / ${overview.failed_jobs}`, sub: `Pages today: ${overview.total_printed_pages_today}` },
              ].map((kpi) => (
                <Card key={kpi.label} padding="md">
                  <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">{kpi.label}</p>
                  <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-900">{kpi.value}</p>
                  <p className="mt-1 text-xs text-slate-500">{kpi.sub}</p>
                </Card>
              ))}
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <Card padding="md" className="space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="font-bold text-slate-900">Connected Physical Printer</h3>
                  <StatusBadge status={overview.printer.status} />
                </div>
                <p className="text-sm font-semibold text-slate-800">{overview.printer.printer_name}</p>
                <p className="text-xs text-slate-500">{overview.printer.message}</p>
                <div className="flex flex-wrap gap-2 pt-1">
                  <StatusBadge status={overview.queue_paused ? 'paused' : 'online'} label={overview.queue_paused ? 'Queue Paused' : 'Queue Active'} />
                  <Button variant="outline" size="sm" onClick={() => void toggleQueuePause()}>
                    {overview.queue_paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
                    <span>{overview.queue_paused ? 'Resume Queue' : 'Pause Queue'}</span>
                  </Button>
                </div>
              </Card>

              <Card padding="md" className="space-y-3">
                <h3 className="font-bold text-slate-900">USB vs Mobile Job Split</h3>
                <div className="grid grid-cols-2 gap-3">
                  <div className="rounded-xl bg-blue-50/70 p-3.5">
                    <div className="flex items-center gap-2 text-xs font-bold text-blue-700">
                      <Usb className="h-4 w-4" /> USB Touchscreen
                    </div>
                    <p className="mt-1.5 text-2xl font-extrabold tabular-nums text-slate-900">
                      {overview.usb_jobs_count}
                    </p>
                  </div>
                  <div className="rounded-xl bg-indigo-50/70 p-3.5">
                    <div className="flex items-center gap-2 text-xs font-bold text-indigo-700">
                      <Smartphone className="h-4 w-4" /> Mobile QR
                    </div>
                    <p className="mt-1.5 text-2xl font-extrabold tabular-nums text-slate-900">
                      {overview.mobile_jobs_count}
                    </p>
                  </div>
                </div>
              </Card>
            </div>

            {aiMetrics && (
              <Card padding="md" className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="font-bold text-slate-900">AI Document Correction &amp; OCR Telemetry</h3>
                    <p className="text-xs text-slate-500">
                      OpenCV edge/perspective correction, enhancement, and Tesseract OCR review status
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge
                      status={aiMetrics.ai_correction_status === 'active' ? 'online' : 'offline'}
                      label={`AI: ${aiMetrics.ai_correction_status}`}
                    />
                    <StatusBadge
                      status={aiMetrics.ocr_processing_status === 'ready' ? 'online' : 'paused'}
                      label={`OCR: ${aiMetrics.ocr_processing_status === 'ready' ? 'Tesseract Ready' : 'Fallback Mode'}`}
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                  {[
                    ['Docs Processed', aiMetrics.documents_processed],
                    ['Edges Detected', aiMetrics.successful_edge_detections],
                    ['Edge Fallbacks', aiMetrics.failed_edge_detections],
                    ['OCR Completed', aiMetrics.ocr_completed_jobs],
                    ['Avg Time', `${aiMetrics.avg_processing_time_ms} ms`],
                    ['Correction Errors', aiMetrics.error_count],
                  ].map(([label, val]) => (
                    <div key={String(label)} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3">
                      <p className="text-[10px] font-bold uppercase tracking-wider text-slate-500">{label}</p>
                      <p className="mt-1 text-lg font-extrabold tabular-nums text-slate-900">{val}</p>
                    </div>
                  ))}
                </div>

                {aiMetrics.recent_errors.length > 0 && (
                  <div className="rounded-xl border border-rose-200 bg-rose-50/60 p-3 text-xs space-y-1">
                    <p className="font-bold text-rose-800">Recent AI Correction Errors / Fallbacks</p>
                    {aiMetrics.recent_errors.slice(0, 5).map((err) => (
                      <p key={err.job_id} className="font-mono text-[11px] text-rose-700">
                        {err.job_id}: {err.error_message}
                      </p>
                    ))}
                  </div>
                )}
              </Card>
            )}
          </div>
        )}

        {/* KIOSKS & PERMANENT QR CODES (MULTI-KIOSK) */}
        {tab === 'kiosks' && (
          <div className="space-y-5 animate-fade-slide">
            <Card padding="md">
              <h3 className="mb-3 font-bold text-slate-900">Register New Kiosk Terminal</h3>
              <form onSubmit={createNewKiosk} className="grid grid-cols-1 gap-3 sm:grid-cols-4">
                <input
                  type="text"
                  required
                  placeholder="Kiosk ID (e.g. KIOSK-02)"
                  value={newKioskId}
                  onChange={(e) => setNewKioskId(e.target.value)}
                  className="rounded-xl border border-slate-300 px-3 py-2 text-xs font-mono"
                />
                <input
                  type="text"
                  required
                  placeholder="Terminal Name"
                  value={newKioskName}
                  onChange={(e) => setNewKioskName(e.target.value)}
                  className="rounded-xl border border-slate-300 px-3 py-2 text-xs"
                />
                <input
                  type="text"
                  required
                  placeholder="Location (e.g. Library Block B)"
                  value={newKioskLocation}
                  onChange={(e) => setNewKioskLocation(e.target.value)}
                  className="rounded-xl border border-slate-300 px-3 py-2 text-xs"
                />
                <Button type="submit" size="sm">
                  <Plus className="h-4 w-4" />
                  <span>Add Kiosk</span>
                </Button>
              </form>
            </Card>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {kiosks.map((k) => (
                <Card key={k.id} padding="md" className="flex flex-col gap-4 sm:flex-row">
                  <div className="flex flex-col items-center justify-center rounded-xl border border-slate-200 bg-slate-50 p-3">
                    <img
                      src={`data:image/png;base64,${k.permanent_qr_image_base64}`}
                      alt={`QR ${k.id}`}
                      className="h-28 w-28"
                    />
                    <span className="mt-1 inline-flex items-center gap-1 text-[10px] font-bold text-slate-600">
                      <QrCode className="h-3 w-3" /> Permanent Sticker
                    </span>
                  </div>
                  <div className="flex-1 space-y-2 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-sm font-extrabold text-slate-900">{k.id}</span>
                      <StatusBadge
                        status={k.controller_online ? 'online' : 'offline'}
                        label={k.controller_online ? 'Controller Online' : 'Controller Offline'}
                      />
                    </div>
                    <p className="font-semibold text-slate-700">
                      {k.name} • {k.location}
                    </p>
                    <p className="text-slate-500">
                      Printer: <strong>{k.printer.printer_name}</strong> ({k.printer.status}) • Queue:{' '}
                      <strong>{k.queue_length}</strong>
                    </p>
                    <p className="truncate font-mono text-[11px] text-blue-700">{k.permanent_qr_url}</p>
                    <div className="flex flex-wrap gap-2 pt-1">
                      <Button size="sm" variant="outline" onClick={() => void rotateToken(k.id)}>
                        <KeyRound className="h-3.5 w-3.5" />
                        <span>{k.has_device_token ? 'Rotate Device Token' : 'Generate Device Token'}</span>
                      </Button>
                    </div>
                  </div>
                </Card>
              ))}
            </div>

            <Modal
              open={Boolean(issuedTokenInfo)}
              onClose={() => setIssuedTokenInfo(null)}
              title={`Device Credential — ${issuedTokenInfo?.kiosk_id}`}
            >
              {issuedTokenInfo && (
                <div className="space-y-3 text-xs">
                  <ToastBanner
                    type="warning"
                    message="Copy this device credential now. For security, it is stored hashed and will not be shown again."
                  />
                  <div className="rounded-xl bg-slate-900 p-3 font-mono text-emerald-300 break-all">
                    {issuedTokenInfo.device_token}
                  </div>
                  <p className="text-slate-600">Run on the kiosk PC / Raspberry Pi controller:</p>
                  <div className="rounded-xl bg-slate-100 p-3 font-mono text-[11px] text-slate-800 break-all">
                    python -m app.pc_agent --server {window.location.origin} --kiosk-id {issuedTokenInfo.kiosk_id} --token {issuedTokenInfo.device_token}
                  </div>
                </div>
              )}
            </Modal>
          </div>
        )}

        {/* LIVE CENTRALIZED PRINT QUEUE */}
        {tab === 'queue' && queueData && (
          <div className="space-y-4 animate-fade-slide">
            <Card padding="sm" className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={queueFilterStatus}
                  onChange={(e) => setQueueFilterStatus(e.target.value)}
                  className="rounded-xl border border-slate-300 px-3 py-2 text-xs font-semibold"
                >
                  <option value="">All Queue States</option>
                  {['waiting', 'printing', 'completed', 'failed', 'cancelled'].map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
                <select
                  value={queueFilterSource}
                  onChange={(e) => setQueueFilterSource(e.target.value)}
                  className="rounded-xl border border-slate-300 px-3 py-2 text-xs font-semibold"
                >
                  <option value="">All Sources (USB + Mobile)</option>
                  <option value="usb">USB Touchscreen</option>
                  <option value="mobile">Mobile QR</option>
                </select>
                <Button size="sm" onClick={() => void loadTab('queue', token)}>Apply</Button>
              </div>

              <Button variant={queueData.queue_paused ? 'success' : 'danger'} size="sm" onClick={() => void toggleQueuePause()}>
                {queueData.queue_paused ? <Play className="h-4 w-4" /> : <Pause className="h-4 w-4" />}
                <span>{queueData.queue_paused ? 'Resume Printing' : 'Pause Printing'}</span>
              </Button>
            </Card>

            <Card padding="none" className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-100 bg-slate-50/80 uppercase text-slate-500">
                  <tr>
                    <th className="p-3.5">Pos</th>
                    <th className="p-3.5">Job ID</th>
                    <th className="p-3.5">Source</th>
                    <th className="p-3.5">Pages × Copies</th>
                    <th className="p-3.5">Amount</th>
                    <th className="p-3.5">Payment</th>
                    <th className="p-3.5">Status</th>
                    <th className="p-3.5">Queued</th>
                    <th className="p-3.5">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {queueData.items.map((item) => (
                    <tr key={item.queue_id} className="hover:bg-slate-50/60">
                      <td className="p-3.5 font-extrabold tabular-nums">
                        {item.queue_position ? `#${item.queue_position}` : '-'}
                        {item.priority > 0 && <span className="ml-1 text-[10px] text-amber-600">(P{item.priority})</span>}
                      </td>
                      <td className="p-3.5 font-mono font-bold text-slate-900">{item.job_id}</td>
                      <td className="p-3.5"><StatusBadge status={item.source_mode} dot={false} /></td>
                      <td className="p-3.5 tabular-nums">{item.pages} × {item.copies}</td>
                      <td className="p-3.5 font-bold tabular-nums">{item.currency} {item.amount}</td>
                      <td className="p-3.5"><StatusBadge status={item.payment_status} dot={false} /></td>
                      <td className="p-3.5">
                        <StatusBadge status={item.queue_status} />
                        {item.last_error && <p className="mt-1 text-[11px] text-rose-600">{item.last_error}</p>}
                      </td>
                      <td className="p-3.5 text-slate-500">{new Date(item.queued_at).toLocaleTimeString()}</td>
                      <td className="p-3.5">
                        <div className="flex flex-wrap gap-1.5">
                          {item.queue_status === 'waiting' && (
                            <Button size="sm" variant="outline" onClick={() => void boostPriority(item.job_id, item.priority + 10)}>
                              <ArrowUp className="h-3 w-3" /> Priority
                            </Button>
                          )}
                          {item.job_status === 'failed' && item.payment_status === 'paid' && (
                            <Button size="sm" variant="primary" onClick={() => void retryJob(item.job_id)}>
                              <RotateCcw className="h-3 w-3" /> Retry
                            </Button>
                          )}
                          {['waiting', 'failed'].includes(item.queue_status) && (
                            <Button size="sm" variant="danger" onClick={() => void cancelJobAdmin(item.job_id)}>
                              <XCircle className="h-3 w-3" /> Cancel
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>
        )}

        {/* ALL JOBS */}
        {tab === 'jobs' && (
          <div className="space-y-4 animate-fade-slide">
            <Card padding="sm" className="flex flex-wrap gap-2.5">
              <input
                type="text"
                placeholder="Search Job ID..."
                value={jobSearch}
                onChange={(e) => setJobSearch(e.target.value)}
                className="rounded-xl border border-slate-300 px-3 py-2 text-xs"
              />
              <select
                value={jobStatusFilter}
                onChange={(e) => setJobStatusFilter(e.target.value)}
                className="rounded-xl border border-slate-300 px-3 py-2 text-xs"
              >
                <option value="">All Statuses</option>
                {['uploaded', 'awaiting_confirmation', 'awaiting_payment', 'payment_successful', 'queued', 'printing', 'completed', 'failed', 'cancelled'].map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>
              <select
                value={jobSourceFilter}
                onChange={(e) => setJobSourceFilter(e.target.value)}
                className="rounded-xl border border-slate-300 px-3 py-2 text-xs"
              >
                <option value="">All Sources</option>
                <option value="usb">USB</option>
                <option value="mobile">Mobile</option>
              </select>
              <input
                type="date"
                value={jobDateFrom}
                onChange={(e) => setJobDateFrom(e.target.value)}
                className="rounded-xl border border-slate-300 px-3 py-2 text-xs"
              />
              <Button size="sm" onClick={() => void loadTab('jobs', token)}>Filter</Button>
            </Card>

            <Card padding="none" className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-100 bg-slate-50/80 uppercase text-slate-500">
                  <tr>
                    <th className="p-3.5">Job ID</th>
                    <th className="p-3.5">Source</th>
                    <th className="p-3.5">Config</th>
                    <th className="p-3.5">Amount</th>
                    <th className="p-3.5">Payment</th>
                    <th className="p-3.5">Status / Printer</th>
                    <th className="p-3.5">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {jobs.map((j) => (
                    <tr key={j.id} className="hover:bg-slate-50/60">
                      <td className="p-3.5 font-mono font-bold">{j.id}</td>
                      <td className="p-3.5"><StatusBadge status={j.source_mode} dot={false} /></td>
                      <td className="p-3.5">{j.selected_pages_count}p × {j.copies} • {j.paper_size} • {j.color_mode.toUpperCase()}</td>
                      <td className="p-3.5 font-bold tabular-nums">{j.currency} {j.total_cost}</td>
                      <td className="p-3.5"><StatusBadge status={j.payment_status} dot={false} /></td>
                      <td className="p-3.5">
                        <StatusBadge status={j.status} />
                        <p className="mt-1 text-[11px] text-slate-500">Printer: {j.printer_status}</p>
                        {j.failure_reason && <p className="text-[11px] text-rose-600">{j.failure_reason}</p>}
                      </td>
                      <td className="p-3.5">
                        <div className="flex flex-wrap gap-1.5">
                          {j.status === 'failed' && j.payment_status === 'paid' && (
                            <Button size="sm" variant="primary" onClick={() => void retryJob(j.id)}>Retry</Button>
                          )}
                          {j.status !== 'completed' && j.status !== 'cancelled' && (
                            <Button size="sm" variant="danger" onClick={() => void cancelJobAdmin(j.id)}>Cancel</Button>
                          )}
                          {j.payment_status === 'paid' && (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => {
                                setRefundJobId(j.id);
                                setRefundAmount(j.total_cost);
                              }}
                            >
                              Refund / Credit
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>
        )}

        {/* PRICING */}
        {tab === 'pricing' && pricing && (
          <Card padding="lg" className="max-w-3xl animate-fade-slide">
            <form onSubmit={savePricing} className="space-y-5">
              <p className="text-xs text-slate-500">
                Pricing updates apply immediately to both USB Touchscreen and Mobile QR customers.
              </p>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                {[
                  ['bw_price_per_page', 'B&W Price per Page'],
                  ['color_price_per_page', 'Color Price per Page'],
                  ['a4_multiplier', 'A4 Multiplier'],
                  ['a3_multiplier', 'A3 Multiplier'],
                  ['letter_multiplier', 'Letter Multiplier'],
                  ['legal_multiplier', 'Legal Multiplier'],
                  ['single_sided_multiplier', 'Single-sided Multiplier'],
                  ['double_sided_multiplier', 'Double-sided Multiplier'],
                  ['additional_copy_multiplier', 'Additional Copy Multiplier'],
                  ['min_payment_amount', 'Minimum Payment Amount'],
                  ['max_copies', 'Max Copies Allowed'],
                  ['max_upload_size_mb', 'Max Upload Size (MB)'],
                  ['max_page_count', 'Max Page Count'],
                ].map(([field, label]) => (
                  <div key={field}>
                    <label className="block text-xs font-bold uppercase text-slate-500">{label}</label>
                    <input
                      type="number"
                      step="0.01"
                      value={pricing[field] ?? ''}
                      onChange={(e) => setPricing({ ...pricing, [field]: e.target.value })}
                      className="mt-1 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                    />
                  </div>
                ))}
              </div>
              <Button type="submit" size="lg">Save Centralized Pricing</Button>
            </form>
          </Card>
        )}

        {/* PRINTERS */}
        {tab === 'printers' && printerData && (
          <div className="space-y-5 animate-fade-slide">
            <Card padding="md" className="flex flex-wrap items-center justify-between gap-4">
              <div>
                <div className="flex items-center gap-2">
                  <p className="text-xs font-bold uppercase text-slate-500">Active Kiosk Printer</p>
                  <StatusBadge status={printerData.current_status.status} />
                </div>
                <p className="mt-1 text-lg font-extrabold">{printerData.current_status.printer_name}</p>
                <p className="text-xs text-slate-600">{printerData.current_status.message}</p>
              </div>
              <Button onClick={() => void runTestPrint()}>Send Test Print</Button>
            </Card>

            <Card padding="md" className="space-y-3">
              <h3 className="font-bold">Detected OS Printers</h3>
              {printerData.detected_printers.length === 0 ? (
                <p className="text-sm text-slate-500">No printers detected by the OS spooler.</p>
              ) : (
                printerData.detected_printers.map((p: any) => (
                  <div key={p.printer_name} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 p-3.5">
                    <div>
                      <p className="font-bold text-slate-900">{p.printer_name}</p>
                      <p className="text-xs text-slate-500">
                        Status: {p.status} • Color: {p.supports_color ? 'Yes' : 'No'} • Duplex: {p.supports_duplex ? 'Yes' : 'No'}
                      </p>
                    </div>
                    <Button variant="outline" size="sm" onClick={() => void selectPrinter(p.printer_name, p.supports_color, p.supports_duplex)}>
                      Select Printer
                    </Button>
                  </div>
                ))
              )}
            </Card>
          </div>
        )}

        {/* TRANSACTIONS */}
        {tab === 'transactions' && (
          <Card padding="none" className="overflow-x-auto animate-fade-slide">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-100 bg-slate-50/80 uppercase text-slate-500">
                <tr>
                  <th className="p-3.5">Transaction Ref</th>
                  <th className="p-3.5">Job ID</th>
                  <th className="p-3.5">Mode</th>
                  <th className="p-3.5">Method</th>
                  <th className="p-3.5">Amount</th>
                  <th className="p-3.5">Status</th>
                  <th className="p-3.5">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {transactions.map((t) => (
                  <tr key={t.transaction_ref}>
                    <td className="p-3.5 font-mono font-bold">{t.transaction_ref}</td>
                    <td className="p-3.5 font-mono">{t.print_job_id}</td>
                    <td className="p-3.5 uppercase">{t.mode}</td>
                    <td className="p-3.5">{t.method}</td>
                    <td className="p-3.5 font-bold tabular-nums">{t.currency} {t.amount}</td>
                    <td className="p-3.5"><StatusBadge status={t.status} dot={false} /></td>
                    <td className="p-3.5 text-slate-500">{new Date(t.created_at).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )}

        {/* REPORTS WITH VISUAL CHARTS */}
        {tab === 'reports' && reports && (
          <div className="space-y-5 animate-fade-slide">
            <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
              {[
                ['Daily Revenue', `${reports.currency_symbol}${reports.daily_revenue}`],
                ['Weekly Revenue', `${reports.currency_symbol}${reports.weekly_revenue}`],
                ['Monthly Revenue', `${reports.currency_symbol}${reports.monthly_revenue}`],
                ['Pages Printed', reports.total_pages_printed],
              ].map(([label, val]) => (
                <Card key={String(label)} padding="md">
                  <p className="text-[11px] font-bold uppercase text-slate-500">{label}</p>
                  <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-900">{val}</p>
                </Card>
              ))}
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {/* 7-Day Revenue Bar Chart */}
              <Card padding="md" className="lg:col-span-2 space-y-4">
                <div className="flex items-center justify-between">
                  <h3 className="font-bold text-slate-900">7-Day Revenue & Volume</h3>
                  <Button size="sm" onClick={() => void exportCsv()}>
                    <Download className="h-4 w-4" />
                    <span>Export CSV</span>
                  </Button>
                </div>
                <div className="flex h-44 items-end gap-2 pt-4">
                  {(reports.daily_series || []).map((d: any) => {
                    const maxRev = Math.max(1, ...(reports.daily_series || []).map((x: any) => x.revenue));
                    const heightPct = Math.max(8, Math.round((d.revenue / maxRev) * 100));
                    return (
                      <div key={d.date} className="flex flex-1 flex-col items-center gap-1.5">
                        <span className="text-[10px] font-bold tabular-nums text-slate-600">
                          {reports.currency_symbol}{d.revenue}
                        </span>
                        <div className="flex h-28 w-full items-end justify-center rounded-lg bg-slate-100 p-1">
                          <div
                            className="w-full rounded-md bg-blue-600 transition-all"
                            style={{ height: `${heightPct}%` }}
                            title={`${d.label}: ${d.jobs} jobs`}
                          />
                        </div>
                        <span className="text-[10px] font-medium text-slate-500">{d.label}</span>
                      </div>
                    );
                  })}
                </div>
              </Card>

              {/* Breakdown Bars */}
              <Card padding="md" className="space-y-4">
                <h3 className="font-bold text-slate-900">Usage Breakdown</h3>
                <div className="space-y-3 text-xs">
                  <div>
                    <div className="flex justify-between font-semibold">
                      <span>USB ({reports.usb_jobs})</span>
                      <span>Mobile ({reports.mobile_jobs})</span>
                    </div>
                    <div className="mt-1.5 flex h-3 overflow-hidden rounded-full bg-slate-100">
                      <div
                        className="bg-blue-600"
                        style={{
                          width: `${
                            reports.usb_jobs + reports.mobile_jobs > 0
                              ? (reports.usb_jobs / (reports.usb_jobs + reports.mobile_jobs)) * 100
                              : 50
                          }%`,
                        }}
                      />
                      <div className="flex-1 bg-indigo-500" />
                    </div>
                  </div>

                  <div>
                    <div className="flex justify-between font-semibold">
                      <span>B&W ({reports.bw_jobs})</span>
                      <span>Color ({reports.color_jobs})</span>
                    </div>
                    <div className="mt-1.5 flex h-3 overflow-hidden rounded-full bg-slate-100">
                      <div
                        className="bg-slate-700"
                        style={{
                          width: `${
                            reports.bw_jobs + reports.color_jobs > 0
                              ? (reports.bw_jobs / (reports.bw_jobs + reports.color_jobs)) * 100
                              : 50
                          }%`,
                        }}
                      />
                      <div className="flex-1 bg-amber-500" />
                    </div>
                  </div>

                  <div>
                    <div className="flex justify-between font-semibold">
                      <span>Completed ({reports.successful_jobs})</span>
                      <span>Failed ({reports.failed_jobs})</span>
                    </div>
                    <div className="mt-1.5 flex h-3 overflow-hidden rounded-full bg-slate-100">
                      <div
                        className="bg-emerald-600"
                        style={{
                          width: `${
                            reports.successful_jobs + reports.failed_jobs > 0
                              ? (reports.successful_jobs / (reports.successful_jobs + reports.failed_jobs)) * 100
                              : 100
                          }%`,
                        }}
                      />
                      <div className="flex-1 bg-rose-500" />
                    </div>
                  </div>
                </div>
              </Card>
            </div>
          </div>
        )}

        {/* SETTINGS & SECURITY */}
        {tab === 'settings' && sysSettings && (
          <div className="space-y-6 animate-fade-slide">
            <Card padding="lg" className="max-w-3xl">
              <form onSubmit={saveSysSettings} className="space-y-4">
                <h3 className="font-bold text-slate-900">Kiosk &amp; Security Configuration</h3>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div>
                    <label className="block text-xs font-bold uppercase text-slate-500">Kiosk Title</label>
                    <input
                      type="text"
                      value={sysSettings.kiosk_title}
                      onChange={(e) => setSysSettings({ ...sysSettings, kiosk_title: e.target.value })}
                      className="mt-1 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-bold uppercase text-slate-500">Session Timeout (s)</label>
                    <input
                      type="number"
                      value={sysSettings.session_timeout_seconds}
                      onChange={(e) => setSysSettings({ ...sysSettings, session_timeout_seconds: Number(e.target.value) })}
                      className="mt-1 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-bold uppercase text-slate-500">QR Token Expiry (s)</label>
                    <input
                      type="number"
                      value={sysSettings.qr_token_ttl_seconds || 300}
                      onChange={(e) => setSysSettings({ ...sysSettings, qr_token_ttl_seconds: Number(e.target.value) })}
                      className="mt-1 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-bold uppercase text-slate-500">File Retention (min)</label>
                    <input
                      type="number"
                      value={sysSettings.file_retention_minutes}
                      onChange={(e) => setSysSettings({ ...sysSettings, file_retention_minutes: Number(e.target.value) })}
                      className="mt-1 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-bold uppercase text-slate-500">Payment Mode</label>
                    <select
                      value={sysSettings.payment_mode}
                      onChange={(e) => setSysSettings({ ...sysSettings, payment_mode: e.target.value })}
                      className="mt-1 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                    >
                      <option value="test">TEST PAYMENT MODE</option>
                      <option value="upi_gateway">Live UPI Gateway</option>
                    </select>
                  </div>
                  <div className="flex items-center gap-2.5 pt-2">
                    <input
                      id="maint-toggle"
                      type="checkbox"
                      checked={sysSettings.maintenance_mode}
                      onChange={(e) => setSysSettings({ ...sysSettings, maintenance_mode: e.target.checked })}
                    />
                    <label htmlFor="maint-toggle" className="text-sm font-bold text-slate-700">
                      Kiosk Maintenance Mode
                    </label>
                  </div>
                </div>
                <Button type="submit">Save Settings</Button>
              </form>
            </Card>

            <Card padding="lg" className="max-w-md">
              <form onSubmit={changePassword} className="space-y-3">
                <div className="flex items-center gap-2 font-bold text-slate-900">
                  <KeyRound className="h-4 w-4 text-blue-600" />
                  <span>Change Admin Password</span>
                </div>
                <input
                  type="password"
                  placeholder="Current Password"
                  required
                  value={curPw}
                  onChange={(e) => setCurPw(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
                <input
                  type="password"
                  placeholder="New Password (min 8 chars)"
                  required
                  minLength={8}
                  value={newPw}
                  onChange={(e) => setNewPw(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
                <Button type="submit" variant="secondary">Update Password</Button>
              </form>
            </Card>

            <Card padding="md">
              <h3 className="mb-3 font-bold">Audit Logs</h3>
              <div className="max-h-64 overflow-y-auto text-xs divide-y divide-slate-100">
                {auditLogs.map((log) => (
                  <div key={log.id} className="py-2">
                    <span className="font-mono text-slate-400">{new Date(log.created_at).toLocaleString()}</span> •{' '}
                    <strong>[{log.actor_type}]</strong> {log.action} {log.resource_id ? `(${log.resource_id})` : ''}
                  </div>
                ))}
              </div>
            </Card>
          </div>
        )}

        {/* Refund Modal */}
        <Modal
          open={Boolean(refundJobId)}
          onClose={() => setRefundJobId(null)}
          title={`Manual Refund / Credit — ${refundJobId}`}
        >
          <form onSubmit={submitRefund} className="space-y-4">
            <select
              value={refundType}
              onChange={(e) => setRefundType(e.target.value as 'refund' | 'credit')}
              className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
            >
              <option value="refund">Refund Record</option>
              <option value="credit">Store Credit Record</option>
            </select>
            <input
              type="number"
              step="0.01"
              required
              value={refundAmount}
              onChange={(e) => setRefundAmount(e.target.value)}
              className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
            />
            <textarea
              required
              placeholder="Reason for refund / credit"
              value={refundReason}
              onChange={(e) => setRefundReason(e.target.value)}
              className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
            />
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => setRefundJobId(null)}>Cancel</Button>
              <Button type="submit" variant="primary">Confirm Record</Button>
            </div>
          </form>
        </Modal>
      </main>
    </div>
  );
};
