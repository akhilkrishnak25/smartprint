import React from 'react';
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react';

interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'outline' | 'danger' | 'ghost' | 'success';
  size?: 'sm' | 'md' | 'lg' | 'touch';
}

export const Button: React.FC<ButtonProps> = ({
  variant = 'primary',
  size = 'md',
  className = '',
  children,
  ...rest
}) => {
  const base =
    'inline-flex items-center justify-center gap-2 font-semibold rounded-xl transition-all duration-150 active:scale-[0.98] disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/60';
  const variants: Record<NonNullable<ButtonProps['variant']>, string> = {
    primary: 'bg-blue-600 text-white shadow-sm hover:bg-blue-700',
    secondary: 'bg-slate-900 text-white shadow-sm hover:bg-slate-800',
    success: 'bg-emerald-600 text-white shadow-sm hover:bg-emerald-700',
    outline: 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 shadow-2xs',
    danger: 'border border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100',
    ghost: 'text-slate-600 hover:bg-slate-100 hover:text-slate-900',
  };
  const sizes: Record<NonNullable<ButtonProps['size']>, string> = {
    sm: 'px-3 py-1.5 text-xs',
    md: 'px-4 py-2.5 text-sm',
    lg: 'px-6 py-3.5 text-base',
    touch: 'px-6 py-4 text-base sm:text-lg rounded-2xl',
  };

  return (
    <button className={`${base} ${variants[variant]} ${sizes[size]} ${className}`} {...rest}>
      {children}
    </button>
  );
};

export const Card: React.FC<{
  children: React.ReactNode;
  className?: string;
  padding?: 'none' | 'sm' | 'md' | 'lg';
}> = ({ children, className = '', padding = 'md' }) => {
  const paddings = { none: '', sm: 'p-4', md: 'p-5 sm:p-6', lg: 'p-6 sm:p-8' };
  return (
    <div
      className={`rounded-2xl border border-slate-200/90 bg-white shadow-xs ${paddings[padding]} ${className}`}
    >
      {children}
    </div>
  );
};

export const StatusBadge: React.FC<{
  status: string;
  label?: string;
  dot?: boolean;
}> = ({ status, label, dot = true }) => {
  const s = status.toLowerCase();
  let cls = 'bg-slate-100 text-slate-700 border-slate-200';
  let dotCls = 'bg-slate-500';

  if (['online', 'completed', 'verified', 'paid', 'ready'].includes(s)) {
    cls = 'bg-emerald-50 text-emerald-700 border-emerald-200';
    dotCls = 'bg-emerald-500';
  } else if (['printing', 'processing', 'queued', 'waiting', 'usb'].includes(s)) {
    cls = 'bg-blue-50 text-blue-700 border-blue-200';
    dotCls = 'bg-blue-500';
  } else if (['mobile'].includes(s)) {
    cls = 'bg-indigo-50 text-indigo-700 border-indigo-200';
    dotCls = 'bg-indigo-500';
  } else if (['busy', 'paused', 'test', 'status_unknown', 'unknown', 'pending', 'awaiting_payment', 'awaiting_confirmation', 'refunded'].includes(s)) {
    cls = 'bg-amber-50 text-amber-800 border-amber-200';
    dotCls = 'bg-amber-500';
  } else if (['offline', 'failed', 'paper_out', 'paper_jam', 'error', 'unavailable', 'cancelled', 'expired'].includes(s)) {
    cls = 'bg-rose-50 text-rose-700 border-rose-200';
    dotCls = 'bg-rose-500';
  }

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold tracking-tight ${cls}`}
    >
      {dot && <span className={`h-1.5 w-1.5 rounded-full ${dotCls}`} />}
      <span className="uppercase">{(label || status).replace(/_/g, ' ')}</span>
    </span>
  );
};

export const ProgressBar: React.FC<{ value: number; className?: string }> = ({
  value,
  className = '',
}) => (
  <div className={`h-2.5 w-full overflow-hidden rounded-full bg-slate-100 ${className}`}>
    <div
      className="h-full rounded-full bg-blue-600 transition-all duration-200"
      style={{ width: `${Math.min(100, Math.max(0, value))}%` }}
    />
  </div>
);

export const ToastBanner: React.FC<{
  type?: 'info' | 'success' | 'error' | 'warning';
  title?: string;
  message: string;
  onDismiss?: () => void;
}> = ({ type = 'info', title, message, onDismiss }) => {
  const styles = {
    info: 'border-blue-200 bg-blue-50/80 text-blue-950',
    success: 'border-emerald-200 bg-emerald-50/80 text-emerald-950',
    warning: 'border-amber-200 bg-amber-50/90 text-amber-950',
    error: 'border-rose-200 bg-rose-50/90 text-rose-900',
  };
  const Icon = type === 'success' ? CheckCircle2 : type === 'info' ? Info : AlertCircle;

  return (
    <div className={`flex items-start justify-between gap-3 rounded-2xl border px-4 py-3 text-sm ${styles[type]}`}>
      <div className="flex items-start gap-2.5">
        <Icon className="mt-0.5 h-4 w-4 shrink-0" />
        <div>
          {title && <p className="font-bold">{title}</p>}
          <p className="leading-relaxed">{message}</p>
        </div>
      </div>
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="rounded-lg p-1 opacity-70 hover:opacity-100">
          <X className="h-4 w-4" />
        </button>
      )}
    </div>
  );
};

export const EmptyState: React.FC<{
  icon: React.ReactNode;
  title: string;
  subtitle: string;
  action?: React.ReactNode;
}> = ({ icon, title, subtitle, action }) => (
  <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-white px-6 py-12 text-center">
    <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-100 text-slate-500">
      {icon}
    </div>
    <h3 className="text-base font-bold text-slate-900">{title}</h3>
    <p className="mt-1 max-w-sm text-sm text-slate-500">{subtitle}</p>
    {action && <div className="mt-4">{action}</div>}
  </div>
);

export const SkeletonBlock: React.FC<{ className?: string }> = ({ className = 'h-24 w-full' }) => (
  <div className={`animate-pulse rounded-2xl bg-slate-200/70 ${className}`} />
);

export const Modal: React.FC<{
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  maxWidth?: string;
}> = ({ open, onClose, title, children, maxWidth = 'max-w-lg' }) => {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/50 p-0 backdrop-blur-[2px] sm:items-center sm:p-4">
      <div
        className={`animate-fade-slide w-full ${maxWidth} rounded-t-3xl bg-white p-6 shadow-2xl sm:rounded-3xl`}
      >
        <div className="mb-4 flex items-center justify-between border-b border-slate-100 pb-3">
          <h3 className="text-lg font-bold text-slate-900">{title}</h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
};
