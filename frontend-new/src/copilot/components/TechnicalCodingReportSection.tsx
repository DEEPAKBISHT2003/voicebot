import React, { useState } from 'react';
import {
  Code2,
  AlertCircle,
  Sparkles,
  ChevronDown,
  ChevronUp,
  FileCode,
  Copy,
  Check,
  Loader2,
  Clock,
} from 'lucide-react';
import type {
  TechnicalCodingReportQualitativeEvaluation,
  TechnicalCodingReportQuestionAssessment,
  TechnicalCodingReportResponse,
  TechnicalCodingReportSubmissionHistoryItem,
} from '../../types/copilot-report';

export interface TechnicalCodingReportSectionProps {
  technicalCoding?: TechnicalCodingReportResponse | null;
}

function isValidScore(val: unknown): val is number {
  return typeof val === 'number' && Number.isFinite(val) && val >= 0 && val <= 10;
}

function formatOutOfTen(val: number): string {
  const rounded = Math.round(val * 100) / 100;
  return `${Number.isInteger(rounded) ? rounded.toString() : rounded.toFixed(2).replace(/\.?0+$/, '')} / 10`;
}

function resolveQuestionScore(
  questionReport: TechnicalCodingReportQuestionAssessment
): number | null {
  const qual: TechnicalCodingReportQualitativeEvaluation | undefined =
    questionReport.qualitative_evaluation;
  const evalStatus = (qual?.evaluation_status || 'NOT_STARTED').toUpperCase();
  if (evalStatus !== 'COMPLETED') {
    return null;
  }

  if (isValidScore(questionReport.question_score)) {
    return Math.round(questionReport.question_score * 100) / 100;
  }

  const ps = qual?.problem_solving_score;
  const cq = qual?.code_quality_score;
  const tc = qual?.time_complexity_score;
  const sc = qual?.space_complexity_score;
  if (isValidScore(ps) && isValidScore(cq) && isValidScore(tc) && isValidScore(sc)) {
    return Math.round((ps * 0.35 + cq * 0.25 + tc * 0.2 + sc * 0.2) * 100) / 100;
  }

  if (isValidScore(qual?.overall_score)) {
    return Math.round(qual!.overall_score! * 100) / 100;
  }

  return null;
}

function resolveCodingRoundScore(
  sessionReport: TechnicalCodingReportResponse,
  assessments: TechnicalCodingReportQuestionAssessment[]
): number | null {
  if (isValidScore(sessionReport.coding_round_score)) {
    return Math.round(sessionReport.coding_round_score * 100) / 100;
  }

  const completedScores = assessments
    .map((qa) => resolveQuestionScore(qa))
    .filter((s): s is number => s !== null);

  if (completedScores.length === 0) {
    return null;
  }

  const sum = completedScores.reduce((acc, s) => acc + s, 0);
  return Math.round((sum / completedScores.length) * 100) / 100;
}

interface QuestionAssessmentBlockProps {
  questionReport: TechnicalCodingReportQuestionAssessment;
  isMultiQuestion: boolean;
}

const QuestionAssessmentBlock: React.FC<QuestionAssessmentBlockProps> = ({
  questionReport,
  isMultiQuestion,
}) => {
  const {
    question_number: questionNumber,
    question_title: questionTitle,
    problem_description: problemDescription,
    difficulty,
    language,
    status: questionStatus,
    attempts_count: attemptsCount,
    latest_submission: latestSubmission,
    selected_submission: selectedSubmission,
    submission_history: submissions = [],
    qualitative_evaluation: qualitative,
  } = questionReport;

  // Track expanded submission code views independently per question
  const defaultExpandedId =
    selectedSubmission?.submission_id ||
    latestSubmission?.submission_id ||
    submissions[submissions.length - 1]?.submission_id ||
    submissions[0]?.submission_id ||
    null;

  const [expandedSubmissionIds, setExpandedSubmissionIds] = useState<Record<string, boolean>>(
    () => (defaultExpandedId ? { [defaultExpandedId]: true } : {})
  );
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const handleCopyCode = async (id: string, code: string) => {
    if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(code);
      setCopiedId(id);
      setTimeout(() => setCopiedId(null), 2000);
    } catch {
      // Fallback if clipboard API is restricted
    }
  };

  const toggleExpand = (id: string) => {
    setExpandedSubmissionIds((prev) => ({
      ...prev,
      [id]: !prev[id],
    }));
  };

  const evalStatus = (qualitative?.evaluation_status || 'NOT_STARTED').toUpperCase();
  const isQualitativeCompleted = evalStatus === 'COMPLETED';
  const isQualitativeRunning = evalStatus === 'PENDING' || evalStatus === 'RUNNING';
  const isQualitativeFailed = evalStatus === 'FAILED';
  const questionScore = resolveQuestionScore(questionReport);
  const displayLang = (language || 'Code').toUpperCase();

  const dimensions = [
    { name: 'Problem Solving', weight: '35%', score: qualitative?.problem_solving_score },
    { name: 'Code Quality', weight: '25%', score: qualitative?.code_quality_score },
    { name: 'Time Complexity', weight: '20%', score: qualitative?.time_complexity_score },
    { name: 'Space Complexity', weight: '20%', score: qualitative?.space_complexity_score },
  ];

  return (
    <div
      className={
        isMultiQuestion
          ? 'bg-white/60 rounded-xl p-5 border border-border-gray space-y-5'
          : 'space-y-6'
      }
      data-testid={isMultiQuestion ? `question-report-${questionNumber}` : undefined}
    >
      {/* Question Header */}
      {isMultiQuestion && (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-border-gray pb-3">
          <div className="space-y-0.5">
            <h3 className="font-bold text-primary text-sm">
              Question {questionNumber}: {questionTitle || 'Technical Coding Problem'}
            </h3>
            {difficulty && (
              <span className="text-[10px] font-semibold text-muted-gray uppercase tracking-wider">
                Difficulty: {difficulty}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {questionStatus && (
              <span className="px-2 py-0.5 rounded font-bold uppercase text-[10px] bg-gray-50 border border-border-gray text-muted-gray">
                {questionStatus}
              </span>
            )}
            <span className="px-2 py-0.5 rounded font-semibold text-[10px] bg-white border border-border-gray text-primary uppercase">
              {displayLang}
            </span>
            <span className="px-2 py-0.5 rounded font-semibold text-[10px] bg-white border border-border-gray text-muted-gray">
              {attemptsCount} {attemptsCount === 1 ? 'Attempt' : 'Attempts'}
            </span>
          </div>
        </div>
      )}

      {/* Problem Description (if available) */}
      {problemDescription && (
        <div
          className="bg-white rounded-lg p-4 border border-border-gray text-xs space-y-1.5"
          data-testid="coding-problem-description"
        >
          <span className="text-[10px] font-bold text-muted-gray uppercase tracking-wider block">
            Problem Description
          </span>
          <p className="text-primary leading-relaxed whitespace-pre-line font-medium">
            {problemDescription}
          </p>
        </div>
      )}

      {/* Question Score & 4-Dimension Evaluation Card */}
      <div
        className="bg-white rounded-xl p-5 border border-border-gray shadow-sm space-y-4"
        data-testid="qualitative-evaluation"
      >
        <div className="flex items-center justify-between border-b border-border-gray pb-2.5">
          <h3 className="font-bold text-primary flex items-center gap-2 text-xs uppercase tracking-wider">
            <Sparkles className="h-4 w-4 text-purple-600" />
            Coding Evaluation
          </h3>
          <span
            className={`text-[10px] font-bold uppercase px-2 py-0.5 rounded border inline-flex items-center gap-1 ${
              isQualitativeCompleted
                ? 'bg-purple-50 text-purple-700 border-purple-200'
                : isQualitativeRunning
                ? 'bg-amber-50 text-amber-700 border-amber-200'
                : isQualitativeFailed
                ? 'bg-red-50 text-red-700 border-red-200'
                : 'bg-gray-50 text-muted-gray border-border-gray'
            }`}
            data-testid="qualitative-status-badge"
          >
            {isQualitativeRunning && <Loader2 className="h-3 w-3 animate-spin" />}
            {evalStatus}
          </span>
        </div>

        {isQualitativeCompleted ? (
          <div className="space-y-4">
            <div className="flex items-baseline gap-2">
              <span
                className="text-4xl font-black text-primary"
                data-testid="question-score"
              >
                {questionScore !== null ? formatOutOfTen(questionScore) : 'Pending'}
              </span>
              <span className="text-xs text-muted-gray font-medium">
                Question Score
              </span>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3" data-testid="qualitative-rubric">
              {dimensions.map((dim) => {
                const hasScore = isValidScore(dim.score);
                const score: number = isValidScore(dim.score) ? dim.score : 0;
                const scoreColor = hasScore
                  ? score >= 8
                    ? 'text-green-600'
                    : score >= 5
                    ? 'text-amber-600'
                    : 'text-red-600'
                  : 'text-muted-gray';

                return (
                  <div
                    key={dim.name}
                    className="p-3 bg-secondary rounded-lg border border-border-gray/60 space-y-1.5"
                    data-testid={`rubric-${dim.name.toLowerCase().replace(/\s+/g, '-')}`}
                  >
                    <div className="flex justify-between items-center text-xs font-bold gap-2">
                      <span className="text-primary text-[11px]">
                        {dim.name} ({dim.weight})
                      </span>
                      <span className={scoreColor}>
                        {hasScore ? `${score}/10` : 'Pending'}
                      </span>
                    </div>
                    <div className="w-full h-1.5 bg-gray-200 rounded-full overflow-hidden">
                      <div
                        className={`h-full rounded-full ${
                          hasScore
                            ? score >= 8
                              ? 'bg-green-500'
                              : score >= 5
                              ? 'bg-amber-500'
                              : 'bg-red-500'
                            : 'bg-gray-300'
                        }`}
                        style={{
                          width: `${hasScore ? Math.min(100, Math.max(0, score * 10)) : 0}%`,
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        ) : isQualitativeRunning ? (
          <div className="p-4 bg-amber-50/60 rounded-lg border border-amber-200/70 text-xs text-amber-800 space-y-1.5">
            <div className="flex items-center gap-2 font-bold">
              <Loader2 className="h-4 w-4 animate-spin text-amber-700" />
              <span>Pending</span>
            </div>
            <p className="text-[11px] text-amber-700 leading-relaxed font-medium">
              Evaluation is running in the background. Scores will appear upon completion.
            </p>
          </div>
        ) : isQualitativeFailed ? (
          <div className="p-4 bg-red-50/60 rounded-lg border border-red-200/70 text-xs text-red-800 space-y-1.5">
            <div className="flex items-center gap-2 font-bold">
              <AlertCircle className="h-4 w-4 text-red-600" />
              <span>Evaluation Failed</span>
            </div>
            <p className="text-[11px] text-red-700 leading-relaxed">
              {qualitative?.error || 'The coding evaluation could not be completed.'}
            </p>
          </div>
        ) : (
          <div className="p-4 bg-secondary rounded-lg border border-border-gray text-xs text-muted-gray italic">
            Evaluation has not been initiated for this question.
          </div>
        )}
      </div>

      {/* Submission History & Source Code Inspector */}
      <div className="space-y-4 pt-2" data-testid="submission-history">
        <div className="flex items-center justify-between border-b border-border-gray pb-2">
          <h3 className="font-bold text-primary flex items-center gap-2 text-xs uppercase tracking-wider">
            <FileCode className="h-4 w-4 text-primary" />
            Submission History &amp; Solution Code
          </h3>
          <span className="text-xs font-bold text-muted-gray">
            {submissions.length} {submissions.length === 1 ? 'Submission' : 'Submissions'}
          </span>
        </div>

        {submissions.length > 0 ? (
          <div className="space-y-3">
            {submissions.map((sub: TechnicalCodingReportSubmissionHistoryItem) => {
              const isExpanded = Boolean(expandedSubmissionIds[sub.submission_id]);
              const isSelected =
                sub.submission_id === selectedSubmission?.submission_id ||
                (!selectedSubmission && sub.submission_number === submissions.length);
              const isLatest =
                Boolean(latestSubmission?.submission_id) &&
                sub.submission_id === latestSubmission?.submission_id;
              const isCopied = copiedId === sub.submission_id;
              const sourceCode = sub.source_code || '';
              const subLang = sub.programming_language || 'code';
              const execStatus = sub.execution_status || sub.status || 'SUBMITTED';
              const hasValidDate =
                Boolean(sub.submitted_at) && !isNaN(Date.parse(sub.submitted_at!));

              return (
                <div
                  key={sub.submission_id}
                  className="bg-white rounded-xl border border-border-gray shadow-sm overflow-hidden"
                  data-testid={`submission-item-${sub.submission_number}`}
                >
                  {/* Submission Header Row */}
                  <div className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-secondary/30">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-bold text-xs text-primary">
                        Attempt #{sub.submission_number}
                      </span>
                      {isSelected && (
                        <span
                          className="px-2 py-0.5 rounded text-[10px] font-bold bg-green-100 text-green-800 border border-green-200"
                          data-testid={`selected-badge-${sub.submission_number}`}
                        >
                          Selected Solution
                        </span>
                      )}
                      {isLatest && (
                        <span
                          className="px-2 py-0.5 rounded text-[10px] font-bold bg-blue-100 text-blue-800 border border-blue-200"
                          data-testid={`latest-badge-${sub.submission_number}`}
                        >
                          Latest Attempt
                        </span>
                      )}
                      <span className="px-2 py-0.5 rounded text-[10px] font-semibold bg-gray-100 text-gray-700 uppercase">
                        {subLang}
                      </span>
                      {hasValidDate && (
                        <span className="text-[11px] text-muted-gray flex items-center gap-1">
                          <Clock className="h-3 w-3" />
                          {new Date(sub.submitted_at!).toLocaleTimeString([], {
                            hour: '2-digit',
                            minute: '2-digit',
                            second: '2-digit',
                          })}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-3">
                      <span
                        className="text-[11px] font-medium text-muted-gray px-2 py-0.5 rounded bg-gray-50 border border-gray-200"
                        data-testid={`execution-status-${sub.submission_number}`}
                      >
                        {execStatus}
                      </span>

                      <button
                        type="button"
                        onClick={() => toggleExpand(sub.submission_id)}
                        className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:text-primary/80 transition-colors px-2 py-1 rounded hover:bg-gray-100"
                        aria-expanded={isExpanded}
                        data-testid={`toggle-code-${sub.submission_number}`}
                      >
                        {isExpanded ? (
                          <>
                            <span>Hide Code</span>
                            <ChevronUp className="h-3.5 w-3.5" />
                          </>
                        ) : (
                          <>
                            <span>View Code</span>
                            <ChevronDown className="h-3.5 w-3.5" />
                          </>
                        )}
                      </button>
                    </div>
                  </div>

                  {/* Expanded Code View */}
                  {isExpanded && (
                    <div className="border-t border-border-gray bg-gray-900 p-4 space-y-2">
                      <div className="flex items-center justify-between text-gray-400 text-xs">
                        <span className="font-mono text-[11px]">
                          {subLang} source code ({sourceCode ? sourceCode.split('\n').length : 0} lines)
                        </span>
                        <button
                          type="button"
                          onClick={() => handleCopyCode(sub.submission_id, sourceCode)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-[11px] font-medium bg-gray-800 text-gray-200 hover:bg-gray-700 hover:text-white transition-colors"
                          data-testid={`copy-code-${sub.submission_number}`}
                        >
                          {isCopied ? (
                            <>
                              <Check className="h-3 w-3 text-green-400" />
                              <span className="text-green-400">Copied</span>
                            </>
                          ) : (
                            <>
                              <Copy className="h-3 w-3" />
                              <span>Copy</span>
                            </>
                          )}
                        </button>
                      </div>

                      <pre
                        className="font-mono text-xs text-gray-100 overflow-x-auto whitespace-pre p-3 rounded bg-black/40 leading-relaxed selection:bg-purple-900 selection:text-white"
                        data-testid={`source-code-${sub.submission_number}`}
                      >
                        <code>{sourceCode}</code>
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="p-4 bg-white rounded-lg border border-border-gray text-xs text-muted-gray italic">
            {isMultiQuestion
              ? 'No candidate submissions were recorded for this question.'
              : 'No candidate submissions were recorded during this session.'}
          </div>
        )}
      </div>
    </div>
  );
};

interface SingleCodingSessionReportProps {
  sessionReport: TechnicalCodingReportResponse;
  sessionIndex?: number;
  totalSessions?: number;
}

const SingleCodingSessionReport: React.FC<SingleCodingSessionReportProps> = ({
  sessionReport,
  sessionIndex = 0,
  totalSessions = 1,
}) => {
  const {
    session_summary: sessionSummary,
    qualitative_evaluation: qualitative,
    submissions = [],
    questions = [],
    selected_submission: selectedSubmission,
    latest_submission: latestSubmission,
    question_reports: questionReports,
  } = sessionReport;

  const roundStatus =
    sessionSummary?.coding_round_status || sessionReport.coding_round_status || 'UNKNOWN';

  // Use backend question_reports when populated; otherwise build single legacy fallback from top-level fields
  const assessments: TechnicalCodingReportQuestionAssessment[] =
    Array.isArray(questionReports) && questionReports.length > 0
      ? questionReports
      : [
          {
            question_id: questions[0]?.question_id || 'legacy-q1',
            question_number: questions[0]?.question_number ?? 1,
            question_title:
              sessionSummary?.question_title ||
              questions[0]?.title ||
              'Technical Coding Problem',
            problem_description:
              sessionSummary?.problem_description ?? questions[0]?.description ?? null,
            difficulty: questions[0]?.difficulty ?? null,
            language:
              sessionSummary?.programming_language ?? questions[0]?.programming_language ?? null,
            status: questions[0]?.status || roundStatus,
            attempts_count: sessionSummary?.submission_attempts_count ?? submissions.length,
            latest_submission: latestSubmission ?? null,
            selected_submission: selectedSubmission ?? null,
            submission_history: submissions,
            qualitative_evaluation: qualitative,
          },
        ];

  const isMultiQuestion = assessments.length > 1;
  const primary = assessments[0];
  const displayLanguage = (primary?.language || 'Code').toUpperCase();
  const primaryAttempts = primary?.attempts_count ?? 0;
  const codingRoundScore = resolveCodingRoundScore(sessionReport, assessments);

  return (
    <div
      className="bg-secondary rounded-xl p-6 border border-border-gray shadow-sm space-y-6"
      data-testid={totalSessions > 1 ? `coding-session-${sessionIndex}` : 'technical-coding-report'}
    >
      {/* Session Header & Badges */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-border-gray pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Code2 className="h-5 w-5 text-primary" />
            <h2 className="font-bold text-primary text-base tracking-tight">
              Technical Coding Assessment
              {totalSessions > 1 && (
                <span className="ml-2 text-xs font-semibold text-muted-gray">
                  (Session {sessionIndex + 1} of {totalSessions})
                </span>
              )}
            </h2>
          </div>
          {!isMultiQuestion && (
            <p className="text-xs text-muted-gray font-medium">
              Question:{' '}
              <span className="font-semibold text-primary">{primary.question_title}</span>
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {/* Overall Coding Round Score */}
          <span
            className="px-2.5 py-1 rounded-md font-bold text-[10px] bg-purple-50 text-purple-800 border border-purple-200"
            data-testid="coding-round-score"
          >
            Coding Round Score:{' '}
            {codingRoundScore !== null ? formatOutOfTen(codingRoundScore) : 'Pending'}
          </span>

          {/* Round Status Badge */}
          <span
            className={`px-2.5 py-1 rounded-md font-bold uppercase tracking-wider text-[10px] border ${
              roundStatus === 'COMPLETED'
                ? 'bg-green-50 text-green-700 border-green-200'
                : roundStatus === 'IN_PROGRESS'
                ? 'bg-blue-50 text-blue-700 border-blue-200'
                : 'bg-gray-50 text-muted-gray border-border-gray'
            }`}
            data-testid="coding-round-status"
          >
            {roundStatus}
          </span>

          {isMultiQuestion ? (
            <span className="px-2.5 py-1 rounded-md font-semibold text-[10px] bg-white border border-border-gray text-primary">
              {assessments.length} Questions
            </span>
          ) : (
            <>
              <span className="px-2.5 py-1 rounded-md font-semibold text-[10px] bg-white border border-border-gray text-primary uppercase">
                {displayLanguage}
              </span>
              <span className="px-2.5 py-1 rounded-md font-semibold text-[10px] bg-white border border-border-gray text-muted-gray">
                {primaryAttempts} {primaryAttempts === 1 ? 'Attempt' : 'Attempts'}
              </span>
            </>
          )}
        </div>
      </div>

      {/* Render each question independently */}
      <div className="space-y-6">
        {assessments.map((qa) => (
          <QuestionAssessmentBlock
            key={qa.question_id || `q-${qa.question_number}`}
            questionReport={qa}
            isMultiQuestion={isMultiQuestion}
          />
        ))}
      </div>
    </div>
  );
};

export const TechnicalCodingReportSection: React.FC<TechnicalCodingReportSectionProps> = ({
  technicalCoding,
}) => {
  // If no technical coding round exists or flag is false, render nothing
  if (!technicalCoding || !technicalCoding.has_technical_coding) {
    return null;
  }

  const sessionList =
    Array.isArray(technicalCoding.sessions) && technicalCoding.sessions.length > 1
      ? technicalCoding.sessions
      : [technicalCoding];

  if (sessionList.length === 1) {
    return <SingleCodingSessionReport sessionReport={sessionList[0]} />;
  }

  return (
    <div className="space-y-6" data-testid="technical-coding-report">
      {sessionList.map((sess, idx) => (
        <SingleCodingSessionReport
          key={sess.session_id || `tc-session-${idx}`}
          sessionReport={sess}
          sessionIndex={idx}
          totalSessions={sessionList.length}
        />
      ))}
    </div>
  );
};
