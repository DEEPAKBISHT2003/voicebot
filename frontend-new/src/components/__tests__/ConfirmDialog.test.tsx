import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ConfirmDialog } from '../ConfirmDialog';

describe('ConfirmDialog', () => {
  it('renders title, message, and custom labels with dialog ARIA attributes', () => {
    render(
      <ConfirmDialog
        isOpen={true}
        title="Publish Question?"
        message="This will replace the currently published problem."
        confirmLabel="Publish Question"
        cancelLabel="Cancel"
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
        testId="test-confirm"
      />
    );

    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveTextContent('Publish Question?');
    expect(dialog).toHaveTextContent('This will replace the currently published problem.');
    expect(screen.getByTestId('test-confirm-cancel-btn')).toHaveTextContent('Cancel');
    expect(screen.getByTestId('test-confirm-confirm-btn')).toHaveTextContent('Publish Question');
  });

  it('calls onCancel on Cancel button, backdrop click, and Escape key when not loading', () => {
    const onCancel = vi.fn();
    render(
      <ConfirmDialog
        isOpen={true}
        title="Delete Item?"
        message="Cannot be undone."
        onConfirm={vi.fn()}
        onCancel={onCancel}
        testId="test-confirm"
      />
    );

    fireEvent.click(screen.getByTestId('test-confirm-cancel-btn'));
    fireEvent.click(screen.getByTestId('test-confirm-backdrop'));
    fireEvent.keyDown(document, { key: 'Escape' });

    expect(onCancel).toHaveBeenCalledTimes(3);
  });

  it('prevents duplicate confirmations and blocks Escape/backdrop while async action is running', async () => {
    let resolveConfirm!: () => void;
    const onConfirm = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveConfirm = resolve;
        })
    );
    const onCancel = vi.fn();

    render(
      <ConfirmDialog
        isOpen={true}
        title="End Round?"
        message="Confirm ending."
        onConfirm={onConfirm}
        onCancel={onCancel}
        testId="test-confirm"
      />
    );

    const confirmBtn = screen.getByTestId('test-confirm-confirm-btn');
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);

    expect(onConfirm).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(screen.getByTestId('test-confirm-backdrop'));
    expect(onCancel).not.toHaveBeenCalled();

    resolveConfirm();
    await waitFor(() => {
      expect(confirmBtn).not.toBeDisabled();
    });
  });

  it('displays inline error banner when error prop is provided and supports dark theme', () => {
    render(
      <ConfirmDialog
        isOpen={true}
        title="Reset Code?"
        message="Reset to starter template."
        variant="warning"
        theme="dark"
        error="Failed to reset."
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
        testId="test-confirm"
      />
    );

    const alert = screen.getByTestId('test-confirm-error');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert).toHaveTextContent('Failed to reset.');
  });
});
