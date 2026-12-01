import React, { useEffect, useId, useRef } from 'react';
import { AlertCircle, AlertTriangle, HelpCircle } from 'lucide-react';
import { Modal } from './Modal';
import { Button } from './Button';

export interface ConfirmDialogProps {
  isOpen: boolean;
  title: string;
  message: React.ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  variant?: 'primary' | 'danger' | 'warning';
  theme?: 'light' | 'dark';
  isLoading?: boolean;
  error?: string | null;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
  testId?: string;
}

export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  isOpen,
  title,
  message,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  variant = 'primary',
  theme = 'light',
  isLoading = false,
  error = null,
  onConfirm,
  onCancel,
  testId = 'confirm-dialog',
}) => {
  const descriptionId = useId();
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const inFlightRef = useRef<boolean>(false);
  const isDark = theme === 'dark';

  useEffect(() => {
    if (!isOpen) {
      inFlightRef.current = false;
      return;
    }
    const timer = setTimeout(() => {
      cancelBtnRef.current?.focus();
    }, 0);
    return () => clearTimeout(timer);
  }, [isOpen]);

  useEffect(() => {
    if (!isLoading) {
      inFlightRef.current = false;
    }
  }, [isLoading]);

  const handleConfirmClick = async () => {
    if (isLoading || inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      await onConfirm();
    } finally {
      inFlightRef.current = false;
    }
  };

  const handleSafeClose = () => {
    if (isLoading || inFlightRef.current) return;
    onCancel();
  };

  const icon =
    variant === 'danger' ? (
      <AlertCircle className={`h-5 w-5 shrink-0 ${isDark ? 'text-red-400' : 'text-red-600'}`} />
    ) : variant === 'warning' ? (
      <AlertTriangle className={`h-5 w-5 shrink-0 ${isDark ? 'text-amber-400' : 'text-amber-600'}`} />
    ) : (
      <HelpCircle className={`h-5 w-5 shrink-0 ${isDark ? 'text-indigo-400' : 'text-indigo-600'}`} />
    );

  const confirmButtonVariant = variant === 'danger' ? 'danger' : 'primary';
  const warningButtonClasses =
    variant === 'warning'
      ? 'bg-amber-600 text-white hover:bg-amber-700 focus-visible:outline-amber-600'
      : '';

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleSafeClose}
      title={title}
      size="sm"
      theme={theme}
      closeOnBackdrop={!isLoading}
      closeOnEscape={!isLoading}
      ariaDescribedBy={descriptionId}
      testId={testId}
      footer={
        <>
          <button
            ref={cancelBtnRef}
            type="button"
            data-testid={`${testId}-cancel-btn`}
            disabled={isLoading}
            onClick={handleSafeClose}
            className={`inline-flex items-center justify-center font-medium rounded-lg px-3 py-1.5 text-xs transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50 disabled:pointer-events-none ${
              isDark
                ? 'border border-slate-700 bg-slate-800 text-slate-200 hover:bg-slate-700 focus-visible:outline-slate-500'
                : 'border border-border-gray bg-white text-primary hover:bg-secondary focus-visible:outline-primary'
            }`}
          >
            {cancelLabel}
          </button>
          <Button
            type="button"
            variant={confirmButtonVariant}
            size="sm"
            isLoading={isLoading}
            disabled={isLoading}
            data-testid={`${testId}-confirm-btn`}
            onClick={handleConfirmClick}
            className={warningButtonClasses}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <div className="flex items-start gap-3">
          <div
            className={`p-2 rounded-lg shrink-0 ${
              variant === 'danger'
                ? isDark
                  ? 'bg-red-950/60 border border-red-800/60'
                  : 'bg-red-50 border border-red-200'
                : variant === 'warning'
                  ? isDark
                    ? 'bg-amber-950/60 border border-amber-800/60'
                    : 'bg-amber-50 border border-amber-200'
                  : isDark
                    ? 'bg-indigo-950/60 border border-indigo-800/60'
                    : 'bg-indigo-50 border border-indigo-200'
            }`}
          >
            {icon}
          </div>
          <div
            id={descriptionId}
            className={`text-xs leading-relaxed ${isDark ? 'text-slate-300' : 'text-slate-700'}`}
          >
            {message}
          </div>
        </div>

        {error && (
          <div
            role="alert"
            data-testid={`${testId}-error`}
            className={`p-2.5 rounded-lg border text-xs flex items-start gap-2 ${
              isDark
                ? 'bg-red-950/60 border-red-800 text-red-200'
                : 'bg-red-50 border-red-200 text-red-700'
            }`}
          >
            <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
            <span>{error}</span>
          </div>
        )}
      </div>
    </Modal>
  );
};
