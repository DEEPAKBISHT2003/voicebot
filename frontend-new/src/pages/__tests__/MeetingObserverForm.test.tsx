import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { MeetingObserver } from '../MeetingObserver';
import * as copilotApi from '../../api/copilot';
import * as interviewApi from '../../api/interview';

const mockNavigate = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'user-form-1', email: 'interviewer@voicebot.com', role: 'USER' },
  }),
}));

vi.mock('../../api/copilot', () => ({
  getActiveCopilotSession: vi.fn(),
  startCopilot: vi.fn(),
  joinCopilotMeeting: vi.fn(),
}));

vi.mock('../../api/interview', () => ({
  parseResumeFile: vi.fn(),
}));

const renderForm = () =>
  render(
    <MemoryRouter initialEntries={['/meeting-observer/new']}>
      <Routes>
        <Route path="/meeting-observer/new" element={<MeetingObserver />} />
      </Routes>
    </MemoryRouter>
  );

describe('MeetingObserver Form Validation, Uploads & Layout', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(copilotApi.getActiveCopilotSession).mockResolvedValue({
      has_active_session: false,
      session_id: null,
    });
    vi.mocked(copilotApi.startCopilot).mockResolvedValue({
      session_id: 'copilot-session-abc',
      status: 'Connecting to audio stream...',
      technical_coding_enabled: false,
    });
    vi.mocked(copilotApi.joinCopilotMeeting).mockResolvedValue({
      status: 'bot_spawned',
    } as any);
  });

  it('renders Interview Details and Candidate Information sections with mandatory JD and optional uploads', async () => {
    renderForm();

    await waitFor(() => {
      expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument();
    });

    expect(screen.getByRole('heading', { name: /Interview Details/i })).toBeInTheDocument();
    const candidateSectionHeading = screen.getByRole('heading', { name: /Candidate Information/i });
    expect(candidateSectionHeading).toBeInTheDocument();

    const candidateSectionCard = candidateSectionHeading.closest('div')?.parentElement;
    expect(candidateSectionCard).toContainElement(screen.getByLabelText(/Candidate Name/i));
    expect(candidateSectionCard).toContainElement(screen.getByLabelText(/Candidate Resume Content/i));

    const jdTextarea = screen.getByLabelText(/Job Description/i) as HTMLTextAreaElement;
    const resumeTextarea = screen.getByLabelText(/Candidate Resume Content/i) as HTMLTextAreaElement;
    expect(jdTextarea.required).toBe(true);
    expect(resumeTextarea.required).toBe(true);
  });

  it('Scenario 1: fails validation when JD is empty or whitespace-only', async () => {
    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_1' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Ada Lovelace' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: '          ' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Experienced systems engineer with Python and distributed computing.' },
    });

    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => {
      expect(screen.getByText(/Job description must be at least 10 characters/i)).toBeInTheDocument();
    });
    expect(copilotApi.startCopilot).not.toHaveBeenCalled();
  });

  it('Scenario 2: succeeds with meeting link + candidate name + resume text + manually entered JD', async () => {
    renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_2' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Alan Turing' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Staff Backend Engineer - Python & PostgreSQL' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: '10 years building compilers, distributed systems, and backend APIs.' },
    });

    fireEvent.click(screen.getByText(/Launch Meeting Observer/i));

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          jd: 'Staff Backend Engineer - Python & PostgreSQL',
          candidate_name: 'Alan Turing',
        })
      );
    });
  });

  it('Scenario 3: succeeds with meeting link + candidate name + resume text + uploaded JD', async () => {
    vi.mocked(interviewApi.parseResumeFile).mockResolvedValueOnce(
      'Extracted JD: Principal Cloud Architect with Kubernetes experience.'
    );

    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    const fileInputs = container.querySelectorAll('input[type="file"]');
    expect(fileInputs.length).toBe(2);

    const jdFile = new File(['dummy jd'], 'jd.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInputs[0], { target: { files: [jdFile] } });

    await waitFor(() => {
      expect((screen.getByLabelText(/Job Description/i) as HTMLTextAreaElement).value).toBe(
        'Extracted JD: Principal Cloud Architect with Kubernetes experience.'
      );
    });

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_3' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Grace Hopper' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Compiler architect and distributed systems leader.' },
    });

    fireEvent.click(screen.getByText(/Launch Meeting Observer/i));

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          jd: 'Extracted JD: Principal Cloud Architect with Kubernetes experience.',
          candidate_name: 'Grace Hopper',
        })
      );
    });
  });

  it('Scenario 4: succeeds with meeting link + candidate name + manual JD + uploaded resume when extraction populates valid text', async () => {
    vi.mocked(interviewApi.parseResumeFile).mockResolvedValueOnce(
      'Extracted Resume: Senior Fullstack Engineer skilled in React, TypeScript, and FastAPI.'
    );

    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    const fileInputs = container.querySelectorAll('input[type="file"]');
    const resumeFile = new File(['dummy resume'], 'resume.docx', {
      type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    });
    fireEvent.change(fileInputs[1], { target: { files: [resumeFile] } });

    await waitFor(() => {
      expect((screen.getByLabelText(/Candidate Resume Content/i) as HTMLTextAreaElement).value).toBe(
        'Extracted Resume: Senior Fullstack Engineer skilled in React, TypeScript, and FastAPI.'
      );
    });

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_4' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Senior Fullstack Engineer - React & FastAPI' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Linus Torvalds' },
    });

    fireEvent.click(screen.getByText(/Launch Meeting Observer/i));

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          jd: 'Senior Fullstack Engineer - React & FastAPI',
          candidate_name: 'Linus Torvalds',
          resume: 'Extracted Resume: Senior Fullstack Engineer skilled in React, TypeScript, and FastAPI.',
        })
      );
    });
  });

  it('Scenario 5: fails validation when candidate resume text is missing or whitespace-only', async () => {
    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_5' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Jane Doe' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: '            ' },
    });

    const form = container.querySelector('form')!;
    fireEvent.submit(form);

    await waitFor(() => {
      expect(screen.getByText(/Resume text must be at least 10 characters/i)).toBeInTheDocument();
    });
    expect(copilotApi.startCopilot).not.toHaveBeenCalled();
  });

  it('Scenario 6: fails validation when meeting link is missing', async () => {
    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Jane Doe' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Experienced software engineer with 8 years in Python.' },
    });

    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => {
      expect(screen.getByText(/Microsoft Teams meeting URL is required/i)).toBeInTheDocument();
    });
    expect(copilotApi.startCopilot).not.toHaveBeenCalled();
  });

  it('Scenario 7: fails validation when candidate name is missing', async () => {
    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_7' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Experienced software engineer with 8 years in Python.' },
    });

    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => {
      expect(screen.getByText(/Candidate name is required/i)).toBeInTheDocument();
    });
    expect(copilotApi.startCopilot).not.toHaveBeenCalled();
  });

  it('Scenario 8: failed JD extraction shows helpful error and allows manual JD entry to launch', async () => {
    vi.mocked(interviewApi.parseResumeFile).mockRejectedValueOnce(new Error('Corrupted JD PDF'));

    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    const fileInputs = container.querySelectorAll('input[type="file"]');
    const badJdFile = new File(['corrupt'], 'bad-jd.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInputs[0], { target: { files: [badJdFile] } });

    await waitFor(() => {
      expect(screen.getByText(/Corrupted JD PDF/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_8' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Margaret Hamilton' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Flight software director and fault-tolerant systems architect.' },
    });

    // Empty JD should still fail validation
    fireEvent.submit(container.querySelector('form')!);
    await waitFor(() => {
      expect(screen.getByText(/Job description must be at least 10 characters/i)).toBeInTheDocument();
    });
    expect(copilotApi.startCopilot).not.toHaveBeenCalled();

    // Manually enter JD and launch
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Principal Systems Engineer - Mission Critical Software' },
    });
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          jd: 'Principal Systems Engineer - Mission Critical Software',
          candidate_name: 'Margaret Hamilton',
        })
      );
    });
  });

  it('Scenario 9: failed resume extraction does not bypass resume validation, but allows manual resume entry', async () => {
    vi.mocked(interviewApi.parseResumeFile).mockRejectedValueOnce(new Error('Unreadable resume PDF'));

    const { container } = renderForm();
    await waitFor(() => expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument());

    const fileInputs = container.querySelectorAll('input[type="file"]');
    const badResumeFile = new File(['corrupt'], 'bad-resume.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInputs[1], { target: { files: [badResumeFile] } });

    await waitFor(() => {
      expect(screen.getByText(/Unreadable resume PDF/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_9' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Senior Systems Engineer - Operating Systems' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Ken Thompson' },
    });

    // Submitting with empty resume textarea must fail validation despite file selection
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => {
      expect(screen.getByText(/Resume text must be at least 10 characters/i)).toBeInTheDocument();
    });
    expect(copilotApi.startCopilot).not.toHaveBeenCalled();

    // Now manually enter resume text and submit
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Co-creator of Unix and Go programming language.' },
    });
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          candidate_name: 'Ken Thompson',
          resume: 'Co-creator of Unix and Go programming language.',
        })
      );
    });
  });
});
