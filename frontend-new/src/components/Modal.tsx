import React, { useEffect, useId } from 'react';
import { X } from 'lucide-react';
import { Button } from './Button';

interface ModalProps {
  isOpen: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  size?: 'sm' | 'md' | 'lg';
  theme?: 'light' | 'dark';
  closeOnBackdrop?: boolean;
  closeOnEscape?: boolean;
  ariaDescribedBy?: string;
  testId?: string;
}

export const Modal: React.FC<ModalProps> = ({
  isOpen,
  onClose,
  title,
  children,
  footer,
  size = 'md',
  theme = 'light',
  closeOnBackdrop = true,
  closeOnEscape = true,
  ariaDescribedBy,
  testId,
}) => {
  const titleId = useId();

  useEffect(() => {
    if (!isOpen || !closeOnEscape) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, closeOnEscape, onClose]);

  if (!isOpen) return null;

  const sizes = {
    sm: 'max-w-md',
    md: 'max-w-lg',
    lg: 'max-w-2xl',
  };

  const isDark = theme === 'dark';

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={ariaDescribedBy}
      data-testid={testId}
    >
      {/* Backdrop */}
      <div
        data-testid={testId ? `${testId}-backdrop` : undefined}
        className={`fixed inset-0 backdrop-blur-xs transition-opacity ${
          isDark ? 'bg-black/70' : 'bg-primary/20'
        }`}
        onClick={() => {
          if (closeOnBackdrop) onClose();
        }}
      />

      {/* Content */}
      <div
        className={`relative w-full ${sizes[size]} transform overflow-hidden rounded-lg border shadow-xl transition-all ${
          isDark
            ? 'bg-slate-900 border-slate-700 text-slate-100'
            : 'bg-white border-border-gray text-primary'
        }`}
      >
        <div
          className={`flex items-center justify-between border-b px-6 py-4 ${
            isDark ? 'border-slate-800' : 'border-border-gray'
          }`}
        >
          <h3
            id={titleId}
            className={`text-base font-semibold ${isDark ? 'text-white' : 'text-primary'}`}
          >
            {title}
          </h3>
          <Button
            variant="outline"
            size="sm"
            aria-label="Close dialog"
            disabled={!closeOnBackdrop && !closeOnEscape}
            className={`p-1 border-none bg-transparent rounded-full ${
              isDark
                ? 'hover:bg-slate-800 text-slate-400 hover:text-white'
                : 'hover:bg-secondary'
            }`}
            onClick={() => {
              if (closeOnEscape || closeOnBackdrop) onClose();
            }}
          >
            <X className={`h-4 w-4 ${isDark ? 'text-slate-400 hover:text-white' : 'text-muted-gray hover:text-primary'}`} />
          </Button>
        </div>
        <div className="px-6 py-4 max-h-[70vh] overflow-y-auto">
          {children}
        </div>
        {footer && (
          <div
            className={`flex items-center justify-end gap-3 border-t px-6 py-4 ${
              isDark ? 'border-slate-800 bg-slate-950/60' : 'border-border-gray bg-secondary'
            }`}
          >
            {footer}
          </div>
        )}
      </div>
    </div>
  );
};
