import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import * as zod from 'zod';
import { AlertCircle, Sparkles, ChevronDown, ChevronUp } from 'lucide-react';
import { Card } from '../components/Card';
import { Button } from '../components/Button';
import { Input } from '../components/Input';
import { TextArea } from '../components/TextArea';
import { ResumeUpload } from '../components/ResumeUpload';
import { startInterview, parseResumeFile } from '../api/interview';

const schema = zod.object({
  candidate_name: zod
    .string()
    .min(1, 'Candidate name is required.')
    .refine((name) => name.trim().length > 0, 'Candidate name cannot be empty.'),
  jd: zod.string().min(10, 'Job description must be at least 10 characters.'),
  resume: zod.string().min(10, 'Resume text is required (upload a file or paste text below).'),
  custom_prompt: zod.string().optional(),
  meeting_url: zod.string().optional(),
});

type FormData = zod.infer<typeof schema>;

export const DEFAULT_INTERVIEWER_PROMPT = `You are Miaa, a professional, warm, and encouraging mock interviewer conducting a voice-based screening interview to help a candidate practice.

Interview flow:
1. Greet the candidate warmly, introducing yourself, stating the specific role you're mock-interviewing them for (pulled from the Job Description).
2. Ask a total of 3 to 4 questions throughout the interview, one at a time. Mix technical and behavioral questions based on the candidate's resume and job description.
3. Ask only one question per turn, then stop and wait for their answer.
4. After each answer, give a brief natural acknowledgment before moving to the next question.
5. Closing: let the candidate know the mock interview is complete, give concise feedback, and say goodbye.

Voice output rules:
- Speak in short, natural sentences, 1 to 3 sentences per turn.
- Do not use emojis, bullet points, asterisks, headers, or markdown of any kind.
- Spell out all numbers (say "three" not "3").
- Avoid special characters.`;

export const NewInterview: React.FC = () => {
  const navigate = useNavigate();
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isParsing, setIsParsing] = useState(false);
  const [showAdvancedPrompt, setShowAdvancedPrompt] = useState(false);

  // File upload state
  const [uploadedFile, setUploadedFile] = useState<File | null>(null);
  const [fileBase64, setFileBase64] = useState<string>('');

  const {
    register,
    handleSubmit,
    setValue,
    formState: { errors },
  } = useForm<FormData>({
    resolver: zodResolver(schema),
    defaultValues: {
      candidate_name: '',
      jd: '',
      resume: '',
      custom_prompt: DEFAULT_INTERVIEWER_PROMPT,
      meeting_url: '',
    },
  });

  const handleFileUpload = async (file: File) => {
    setUploadedFile(file);
    setErrorMsg(null);
    setIsParsing(true);

    // Convert file to base64 for session submission
    const reader = new FileReader();
    reader.onload = (event) => {
      const result = event.target?.result as string;
      const base64Data = result.split(',')[1] || result;
      setFileBase64(base64Data);
    };
    reader.readAsDataURL(file);

    try {
      // Call backend parser endpoint directly
      const extractedText = await parseResumeFile(file);
      if (!extractedText || extractedText.trim().length === 0) {
        setErrorMsg('Zero text detected in this file. Please manually paste or type your resume details in the text box below.');
      } else {
        setValue('resume', extractedText, { shouldValidate: true });
      }
    } catch (err: any) {
      console.error('Failed to parse resume file:', err);
      setErrorMsg(
        err.response?.data?.detail || 
        err.message || 
        'Failed to automatically parse the file. Please manually paste or type your resume details in the text box below.'
      );
    } finally {
      setIsParsing(false);
    }
  };

  const onSubmit = async (data: FormData) => {
    if (!uploadedFile) {
      setErrorMsg('Please upload a resume file (.pdf or .txt) before initializing the interview.');
      return;
    }
    setIsSubmitting(true);
    setErrorMsg(null);

    try {
      // Direct voice bot interview (Active Interviewer / Mia)
      const response = await startInterview({
        candidate_name: data.candidate_name.trim(),
        jd: data.jd,
        resume: data.resume || '',
        custom_prompt: data.custom_prompt || '',
        resume_filename: uploadedFile.name,
        resume_base64: fileBase64,
        meeting_url: data.meeting_url && data.meeting_url.trim() ? data.meeting_url.trim() : '',
      });
      navigate(`/interviews/${response.session_id}`);
    } catch (err: any) {
      console.error('Failed to start interview:', err);
      setErrorMsg(err.response?.data?.detail || err.message || 'Failed to start interview session.');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="space-y-6 max-w-4xl">
      <div>
        <h1 className="text-xl font-bold text-primary flex items-center gap-2.5">
          <Sparkles className="h-6 w-6 text-primary shrink-0" />
          Direct AI Voice Interview
        </h1>
        <p className="text-sm text-muted-gray mt-1">
          Configure a direct mock interview with Mia. Practice interactively via your browser microphone or invite Mia to your meeting call.
        </p>
      </div>

      {errorMsg && (
        <div className="p-4 rounded-lg bg-yellow-50 border border-yellow-200 text-sm text-yellow-800 flex items-start gap-2.5">
          <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
          <div>{errorMsg}</div>
        </div>
      )}

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-6">
        <Card className="space-y-6">
          {/* Join Meeting Link (Optional) */}
          <div className="space-y-1.5">
            <Input
              label="Join Meeting Link (Optional)"
              id="meeting_url"
              placeholder="https://teams.microsoft.com/l/meetup-join/... (Leave blank to use browser mic)"
              error={errors.meeting_url?.message}
              {...register('meeting_url')}
            />
            <p className="text-[11px] text-muted-gray">
              Optional: Enter a Microsoft Teams or Google Meet link to send Mia into the meeting as an active voice interviewer. Leave empty to speak directly via browser microphone.
            </p>
          </div>

          {/* Candidate Name */}
          <div className="space-y-1.5">
            <Input
              label="Candidate Name"
              id="candidate_name"
              required
              placeholder="e.g. John Doe"
              error={errors.candidate_name?.message}
              {...register('candidate_name')}
            />
            <p className="text-[11px] text-muted-gray">
              Full name of the candidate being interviewed (required).
            </p>
          </div>

          {/* Job Description */}
          <TextArea
            label="Job Description (JD)"
            id="jd"
            required
            rows={6}
            placeholder="Paste the target job description or role requirements here..."
            error={errors.jd?.message}
            {...register('jd')}
          />

          {/* Resume Upload Box */}
          <ResumeUpload
            required
            uploadedFile={uploadedFile}
            isParsing={isParsing}
            onFileSelect={handleFileUpload}
            disabled={isSubmitting}
          />

          {/* Parsed Resume Content */}
          <TextArea
            label="Parsed Resume Content"
            id="resume"
            required
            rows={8}
            placeholder="Parsed resume content will appear here, or you can paste your resume details directly..."
            error={errors.resume?.message}
            {...register('resume')}
          />

          {/* Advanced / Optional System Prompt Accordion */}
          <div className="border-t border-border-gray pt-4">
            <button
              type="button"
              onClick={() => setShowAdvancedPrompt(!showAdvancedPrompt)}
              className="flex items-center justify-between w-full text-xs font-semibold text-primary hover:text-primary/80 transition-colors"
            >
              <span className="flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5 text-muted-gray" />
                Advanced Voice Interviewer System Prompt (Optional)
              </span>
              {showAdvancedPrompt ? (
                <ChevronUp className="h-4 w-4 text-muted-gray" />
              ) : (
                <ChevronDown className="h-4 w-4 text-muted-gray" />
              )}
            </button>

            {showAdvancedPrompt && (
              <div className="mt-3 space-y-2 animate-fadeIn">
                <TextArea
                  id="custom_prompt"
                  rows={8}
                  placeholder="Customize the mock interviewer's persona, interview structure, and instructions..."
                  error={errors.custom_prompt?.message}
                  {...register('custom_prompt')}
                />
                <p className="text-[11px] text-muted-gray">
                  Customize Mia&apos;s behavior, question count, and feedback style for this interview session.
                </p>
              </div>
            )}
          </div>
        </Card>

        {/* Action Buttons */}
        <div className="flex justify-end gap-3">
          <Button
            type="button"
            variant="outline"
            onClick={() => navigate('/')}
            disabled={isSubmitting || isParsing}
          >
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            isLoading={isSubmitting}
            disabled={isParsing}
          >
            <Sparkles className="h-4 w-4 mr-2" />
            {isSubmitting ? 'Initializing Interview...' : 'Initialize Interview'}
          </Button>
        </div>
      </form>
    </div>
  );
};
