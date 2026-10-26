import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { ResumeUpload } from '../ResumeUpload';

describe('ResumeUpload component', () => {
  it('renders upload instructions including DOCX format', () => {
    const handleFileSelect = vi.fn();
    render(
      <ResumeUpload
        uploadedFile={null}
        isParsing={false}
        onFileSelect={handleFileSelect}
      />
    );

    expect(screen.getByText('Click or drag PDF, DOCX, or TXT to upload')).toBeInTheDocument();
    expect(screen.getByText('Supports PDF, DOCX, TXT up to 10MB')).toBeInTheDocument();
  });

  it('triggers onFileSelect when a .docx file is uploaded', () => {
    const handleFileSelect = vi.fn();
    const { container } = render(
      <ResumeUpload
        uploadedFile={null}
        isParsing={false}
        onFileSelect={handleFileSelect}
      />
    );

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).toBeInTheDocument();
    expect(input.accept).toContain('.docx');

    const file = new File(['dummy docx content'], 'resume.docx', {
      type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    });

    fireEvent.change(input, { target: { files: [file] } });
    expect(handleFileSelect).toHaveBeenCalledWith(file);
  });
});
