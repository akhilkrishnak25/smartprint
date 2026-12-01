import { useEffect, useRef, useState } from 'react';

interface UseKioskGuardOptions {
  enabled: boolean;
  timeoutSeconds: number;
  hasActiveWork: boolean;
  onTimeoutReset: () => void;
}

/**
 * Enforces browser-level kiosk protections (blocks right-click context menu,
 * restricts navigation/devtools shortcuts) and manages inactivity auto-reset.
 */
export function useKioskGuard({
  enabled,
  timeoutSeconds,
  hasActiveWork,
  onTimeoutReset,
}: UseKioskGuardOptions) {
  const [secondsLeft, setSecondsLeft] = useState(timeoutSeconds);
  const lastActivityRef = useRef<number>(Date.now());

  useEffect(() => {
    lastActivityRef.current = Date.now();
    setSecondsLeft(timeoutSeconds);
  }, [timeoutSeconds, hasActiveWork]);

  useEffect(() => {
    if (!enabled) return;

    const handleContextMenu = (e: MouseEvent) => {
      e.preventDefault();
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      const key = e.key.toLowerCase();
      // Block common browser escape / devtools / new-tab shortcuts in kiosk mode
      if (
        e.key === 'F12' ||
        (e.ctrlKey && ['l', 'n', 't', 'w', 'u', 's', 'p'].includes(key)) ||
        (e.ctrlKey && e.shiftKey && ['i', 'j', 'c'].includes(key)) ||
        (e.altKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight'))
      ) {
        e.preventDefault();
      }
      lastActivityRef.current = Date.now();
    };

    const recordActivity = () => {
      lastActivityRef.current = Date.now();
    };

    window.addEventListener('contextmenu', handleContextMenu);
    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('pointerdown', recordActivity);
    window.addEventListener('mousemove', recordActivity);

    const timer = window.setInterval(() => {
      if (!hasActiveWork) {
        setSecondsLeft(timeoutSeconds);
        return;
      }
      const elapsed = Math.floor((Date.now() - lastActivityRef.current) / 1000);
      const remaining = Math.max(0, timeoutSeconds - elapsed);
      setSecondsLeft(remaining);
      if (remaining === 0) {
        lastActivityRef.current = Date.now();
        onTimeoutReset();
      }
    }, 1000);

    return () => {
      window.removeEventListener('contextmenu', handleContextMenu);
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('pointerdown', recordActivity);
      window.removeEventListener('mousemove', recordActivity);
      window.clearInterval(timer);
    };
  }, [enabled, timeoutSeconds, hasActiveWork, onTimeoutReset]);

  return {
    secondsLeft,
    resetTimer: () => {
      lastActivityRef.current = Date.now();
      setSecondsLeft(timeoutSeconds);
    },
  };
}
