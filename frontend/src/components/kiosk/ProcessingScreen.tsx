import React from 'react';
import { Loader2, ShieldCheck } from 'lucide-react';

export const ProcessingScreen: React.FC = () => {
  return (
    <div className="mx-auto max-w-2xl rounded-3xl border border-slate-200 bg-white p-10 text-center shadow-sm">
      <div className="mx-auto mb-5 flex h-16 w-16 items-center justify-center rounded-2xl bg-blue-50 text-blue-600">
        <Loader2 className="h-9 w-9 animate-spin" />
      </div>
      <h2 className="text-2xl font-bold text-slate-900">Preparing Your Document</h2>
      <p className="mt-2 text-slate-600">
        Checking orientation, page margins, tilt alignment, and blank pages...
      </p>
      <div className="mx-auto mt-6 flex max-w-md items-center gap-3 rounded-2xl border border-emerald-100 bg-emerald-50 p-4 text-left text-xs text-emerald-900">
        <ShieldCheck className="h-5 w-5 shrink-0 text-emerald-600" />
        <span>
          Content Preservation Guarantee: Text, names, ID numbers, QR codes, and signatures are never
          altered or rewritten.
        </span>
      </div>
    </div>
  );
};
