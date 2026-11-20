import React, { useState, useEffect, useCallback } from 'react';
import {
  Code,
  Sparkles,
  CheckCircle,
  Eye,
  Send,
  Pause,
  Play,
  StopCircle,
  Trash2,
  Edit3,
  ArrowUp,
  ArrowDown,
  AlertCircle,
  X,
  FileCode,
  ShieldCheck,
  Check,
  RefreshCw,
  Lightbulb,
  RotateCcw,
} from 'lucide-react';
import {
  getTechnicalQuestions,
  generateTechnicalQuestions,
  approveTechnicalQuestion,
  publishTechnicalQuestion,
  unpublishTechnicalQuestion,
  deleteTechnicalQuestion,
  reorderTechnicalQuestions,
  updateTechnicalQuestion,
  recommendNextTechnicalQuestion,
  controlTechnicalCodingRound,
  type InterviewerQuestion,
  type QuestionGenerationPayload,
  type QuestionUpdatePayload,
  type QuestionRecommendation,
} from '../../api/copilot';

interface TechnicalCodingInterviewerPanelProps {
  sessionId: string;
}

export const TechnicalCodingInterviewerPanel: React.FC<TechnicalCodingInterviewerPanelProps> = ({
  sessionId,
}) => {
  const [questions, setQuestions] = useState<InterviewerQuestion[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  // Round Control State
  const [roundStatus, setRoundStatus] = useState<string>('IN_PROGRESS');
  const [isControllingRound, setIsControllingRound] = useState<boolean>(false);

  // Advisory Recommendation State
  const [recommendation, setRecommendation] = useState<QuestionRecommendation | null>(null);

  // AI Generator Modal
  const [showGenerateModal, setShowGenerateModal] = useState<boolean>(false);
  const [genDifficulty, setGenDifficulty] = useState<'easy' | 'medium' | 'hard'>('medium');
  const [genTopics, setGenTopics] = useState<string>('Arrays, Hash Maps, Strings');
  const [genCount, setGenCount] = useState<number>(2);
  const [genInstructions, setGenInstructions] = useState<string>('');
  const [isGenerating, setIsGenerating] = useState<boolean>(false);

  // Question Inspector / Editor Modal
  const [selectedQuestion, setSelectedQuestion] = useState<InterviewerQuestion | null>(null);
  const [isEditing, setIsEditing] = useState<boolean>(false);
  const [editForm, setEditForm] = useState<QuestionUpdatePayload>({});
  const [isSavingEdit, setIsSavingEdit] = useState<boolean>(false);

  // Active published question tracker
  const publishedQuestion = questions.find((q) => q.status === 'PUBLISHED');

  const flashSuccess = (msg: string) => {
    setSuccessMessage(msg);
    setTimeout(() => setSuccessMessage(null), 3500);
  };

  const loadQuestions = useCallback(async () => {
    if (!sessionId) return;
    try {
      setError(null);
      const data = await getTechnicalQuestions(sessionId);
      setQuestions(data);
    } catch (err: any) {
      console.error('Failed to load technical questions:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to load questions');
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  const loadRecommendation = useCallback(async () => {
    if (!sessionId) return;
    try {
      const rec = await recommendNextTechnicalQuestion(sessionId);
      setRecommendation(rec);
    } catch (err: any) {
      console.warn('Failed to load question recommendation:', err);
    }
  }, [sessionId]);

  useEffect(() => {
    loadQuestions();
    loadRecommendation();
  }, [loadQuestions, loadRecommendation]);

  // Round Control Handlers
  const handleRoundControl = async (action: 'PAUSE' | 'RESUME' | 'END') => {
    if (action === 'END') {
      const confirmEnd = window.confirm(
        'Are you sure you want to end the technical coding round? The candidate will no longer be able to run code.'
      );
      if (!confirmEnd) return;
    }

    setIsControllingRound(true);
    try {
      const res = await controlTechnicalCodingRound(sessionId, action);
      setRoundStatus(res.status);
      flashSuccess(`Coding round ${action.toLowerCase()}d successfully.`);
      await loadQuestions();
    } catch (err: any) {
      console.error(`Failed to ${action} coding round:`, err);
      setError(err?.response?.data?.detail || err?.message || `Failed to ${action} round`);
    } finally {
      setIsControllingRound(false);
    }
  };

  // AI Question Generation Handler
  const handleGenerateQuestions = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsGenerating(true);
    setError(null);

    const payload: QuestionGenerationPayload = {
      difficulty: genDifficulty,
      topics: genTopics.split(',').map((t) => t.trim()).filter(Boolean),
      number_of_questions: genCount,
      custom_instructions: genInstructions.trim() || undefined,
    };

    try {
      const newQuestions = await generateTechnicalQuestions(sessionId, payload);
      setQuestions(newQuestions);
      setShowGenerateModal(false);
      flashSuccess(`Generated ${newQuestions.length} technical coding question(s) via AI.`);
      await loadRecommendation();
    } catch (err: any) {
      console.error('AI question generation failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'AI Question Generation failed');
    } finally {
      setIsGenerating(false);
    }
  };

  // Approve Question
  const handleApprove = async (questionId: string) => {
    try {
      setError(null);
      const updated = await approveTechnicalQuestion(sessionId, questionId);
      setQuestions((prev) => prev.map((q) => (q.id === questionId ? updated : q)));
      flashSuccess(`Question "${updated.title}" approved.`);
      await loadRecommendation();
    } catch (err: any) {
      console.error('Approve failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to approve question');
    }
  };

  // Publish Question
  const handlePublish = async (questionId: string) => {
    const qToPublish = questions.find((q) => q.id === questionId);
    if (!qToPublish) return;

    const confirmPub = window.confirm(
      `Publish "${qToPublish.title}" to the candidate workspace? This will replace any currently published problem.`
    );
    if (!confirmPub) return;

    try {
      setError(null);
      const updated = await publishTechnicalQuestion(sessionId, questionId);
      flashSuccess(`Published "${updated.title}" to candidate workspace.`);
      await loadQuestions();
      await loadRecommendation();
    } catch (err: any) {
      console.error('Publish failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to publish question');
    }
  };

  // Unpublish Question
  const handleUnpublish = async (questionId: string) => {
    try {
      setError(null);
      const updated = await unpublishTechnicalQuestion(sessionId, questionId);
      flashSuccess(`Unpublished question "${updated.title}".`);
      await loadQuestions();
      await loadRecommendation();
    } catch (err: any) {
      console.error('Unpublish failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to unpublish question');
    }
  };

  // Delete Draft Question
  const handleDelete = async (questionId: string) => {
    const confirmDel = window.confirm('Are you sure you want to delete this question?');
    if (!confirmDel) return;

    try {
      setError(null);
      await deleteTechnicalQuestion(sessionId, questionId);
      setQuestions((prev) => prev.filter((q) => q.id !== questionId));
      flashSuccess('Question deleted.');
      if (selectedQuestion?.id === questionId) {
        setSelectedQuestion(null);
      }
      await loadRecommendation();
    } catch (err: any) {
      console.error('Delete failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to delete question');
    }
  };

  // Reorder Questions (Move up or down)
  const handleMoveOrder = async (index: number, direction: 'up' | 'down') => {
    const targetIndex = direction === 'up' ? index - 1 : index + 1;
    if (targetIndex < 0 || targetIndex >= questions.length) return;

    const reordered = [...questions];
    const [moved] = reordered.splice(index, 1);
    reordered.splice(targetIndex, 0, moved);

    const orders = reordered.map((q, idx) => ({
      question_id: q.id,
      question_number: idx + 1,
    }));

    try {
      setError(null);
      const updated = await reorderTechnicalQuestions(sessionId, orders);
      setQuestions(updated);
      flashSuccess('Questions reordered.');
    } catch (err: any) {
      console.error('Reorder failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to reorder questions');
    }
  };

  // Open Edit Modal
  const openInspector = (q: InterviewerQuestion, editMode: boolean = false) => {
    setSelectedQuestion(q);
    setIsEditing(editMode);
    setEditForm({
      title: q.title,
      description: q.description,
      difficulty: q.difficulty,
      topic: q.topic || '',
      constraints: q.constraints || [],
      input_format: q.input_format || '',
      output_format: q.output_format || '',
      starter_code: q.starter_code || {},
      examples: q.examples || [],
      visible_test_cases: q.visible_test_cases || [],
      hidden_test_cases: q.hidden_test_cases || [],
      solution_approach: q.solution_approach || '',
      expected_time_complexity: q.expected_time_complexity || '',
      expected_space_complexity: q.expected_space_complexity || '',
      evaluation_guidance: q.evaluation_guidance || '',
    });
  };

  const handleSaveEdit = async () => {
    if (!selectedQuestion) return;
    setIsSavingEdit(true);
    try {
      const updated = await updateTechnicalQuestion(sessionId, selectedQuestion.id, editForm);
      setQuestions((prev) => prev.map((q) => (q.id === updated.id ? updated : q)));
      setSelectedQuestion(updated);
      setIsEditing(false);
      flashSuccess(`Question "${updated.title}" updated.`);
    } catch (err: any) {
      console.error('Save edit failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to save question edits');
    } finally {
      setIsSavingEdit(false);
    }
  };

  return (
    <div className="bg-secondary rounded-xl border border-border-gray shadow-sm overflow-hidden" data-testid="technical-coding-interviewer-panel">
      {/* Top Banner / Controls */}
      <div className="p-4 bg-white border-b border-border-gray flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-lg bg-indigo-50 border border-indigo-100 text-indigo-600">
            <Code className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-bold text-primary">Technical Coding Round Management</h3>
              <span
                className={`px-2 py-0.5 text-[10px] font-black uppercase tracking-wider rounded-full border ${
                  roundStatus === 'IN_PROGRESS'
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200 animate-pulse'
                    : roundStatus === 'PAUSED'
                    ? 'bg-amber-50 text-amber-700 border-amber-200'
                    : 'bg-gray-100 text-gray-700 border-gray-200'
                }`}
              >
                {roundStatus}
              </span>
            </div>
            <p className="text-xs text-muted-gray">
              {publishedQuestion ? (
                <span>
                  Currently published:{' '}
                  <strong className="text-emerald-700">Q{publishedQuestion.question_number}: {publishedQuestion.title}</strong>
                </span>
              ) : (
                'No question is currently published to candidate.'
              )}
            </p>
          </div>
        </div>

        {/* Action Buttons: Pause/Resume/End and Generate Questions */}
        <div className="flex items-center gap-2 flex-wrap">
          {roundStatus === 'IN_PROGRESS' ? (
            <button
              onClick={() => handleRoundControl('PAUSE')}
              disabled={isControllingRound}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold border border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100 transition-colors shadow-2xs"
            >
              <Pause className="h-3.5 w-3.5" />
              Pause Round
            </button>
          ) : roundStatus === 'PAUSED' ? (
            <button
              onClick={() => handleRoundControl('RESUME')}
              disabled={isControllingRound}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold border border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100 transition-colors shadow-2xs"
            >
              <Play className="h-3.5 w-3.5" />
              Resume Round
            </button>
          ) : null}

          {roundStatus !== 'COMPLETED' && (
            <button
              onClick={() => handleRoundControl('END')}
              disabled={isControllingRound}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold border border-red-300 bg-red-50 text-red-700 hover:bg-red-100 transition-colors shadow-2xs"
            >
              <StopCircle className="h-3.5 w-3.5" />
              End Round
            </button>
          )}

          <button
            onClick={() => setShowGenerateModal(true)}
            data-testid="generate-questions-btn"
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white transition-colors shadow-sm"
          >
            <Sparkles className="h-3.5 w-3.5" />
            Generate Questions
          </button>
        </div>
      </div>

      {/* Notifications */}
      {error && (
        <div className="m-4 p-3 rounded-lg bg-red-50 border border-red-200 text-xs text-red-700 flex items-start gap-2">
          <AlertCircle className="h-4 w-4 text-red-600 shrink-0 mt-0.5" />
          <span>{error}</span>
          <button onClick={() => setError(null)} className="ml-auto text-red-500 hover:text-red-700">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {successMessage && (
        <div className="m-4 p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-700 flex items-center gap-2">
          <Check className="h-4 w-4 text-emerald-600 shrink-0" />
          <span>{successMessage}</span>
        </div>
      )}

      {/* AI Next Question Recommendation Advisory Box */}
      {recommendation && recommendation.recommended_question_id && (
        <div className="mx-4 mt-4 p-3.5 bg-indigo-50/70 border border-indigo-200 rounded-xl flex flex-col md:flex-row items-start md:items-center justify-between gap-3">
          <div className="flex items-start gap-2.5">
            <div className="p-1.5 bg-indigo-600 text-white rounded-lg shrink-0 mt-0.5">
              <Lightbulb className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-[10px] font-black uppercase text-indigo-700 tracking-wider">AI Advisory Suggestion</span>
                <span className="text-xs font-bold text-gray-900">
                  Q{recommendation.recommended_question_number}: {recommendation.title}
                </span>
                <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800 border border-indigo-200">
                  {recommendation.difficulty}
                </span>
              </div>
              <p className="text-xs text-indigo-900/80 mt-0.5 leading-relaxed">{recommendation.reason}</p>
            </div>
          </div>

          <div className="shrink-0 flex items-center gap-2 self-end md:self-center">
            <button
              onClick={() => handlePublish(recommendation.recommended_question_id!)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white transition-colors shadow-2xs"
            >
              <Send className="h-3 w-3" />
              Publish Now
            </button>
          </div>
        </div>
      )}

      {/* Question Table / List */}
      <div className="p-4">
        {loading ? (
          <div className="text-center py-8 text-xs text-muted-gray flex items-center justify-center gap-2">
            <RefreshCw className="h-4 w-4 animate-spin text-indigo-600" />
            Loading coding questions...
          </div>
        ) : questions.length === 0 ? (
          <div className="text-center py-10 border-2 border-dashed border-gray-200 rounded-xl bg-white/50 space-y-3">
            <Code className="h-8 w-8 text-gray-300 mx-auto" />
            <h4 className="text-sm font-bold text-gray-700">No Coding Questions Configured</h4>
            <p className="text-xs text-gray-500 max-w-md mx-auto">
              Click <strong className="text-indigo-600">Generate Questions</strong> to have AI synthesize tailored coding problems, starter templates, and test cases based on the job description.
            </p>
            <button
              onClick={() => setShowGenerateModal(true)}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white shadow-xs"
            >
              <Sparkles className="h-3.5 w-3.5" />
              Generate Questions via AI
            </button>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs text-muted-gray font-semibold px-2">
              <span>{questions.length} Question(s) Prepared</span>
              <span className="text-[11px] text-gray-400">Drag or use arrows to change sequence</span>
            </div>

            <div className="divide-y divide-gray-100 bg-white rounded-xl border border-border-gray shadow-xs overflow-hidden">
              {questions.map((q, idx) => {
                const isPub = q.status === 'PUBLISHED';
                const isApproved = q.status === 'APPROVED';
                const isSuperseded = q.status === 'SUPERSEDED';

                return (
                  <div
                    key={q.id}
                    className={`p-4 transition-colors flex flex-col md:flex-row items-start md:items-center justify-between gap-4 ${
                      isPub ? 'bg-emerald-50/50' : isSuperseded ? 'bg-amber-50/20' : 'hover:bg-slate-50/70'
                    }`}
                  >
                    {/* Left: Sequence + Title + Status */}
                    <div className="flex items-start gap-3 flex-1 min-w-0">
                      {/* Move sequence buttons */}
                      <div className="flex flex-col gap-1 pt-0.5">
                        <button
                          onClick={() => handleMoveOrder(idx, 'up')}
                          disabled={idx === 0}
                          title="Move up"
                          className="p-1 rounded text-gray-400 hover:text-gray-700 disabled:opacity-20 hover:bg-gray-100"
                        >
                          <ArrowUp className="h-3 w-3" />
                        </button>
                        <button
                          onClick={() => handleMoveOrder(idx, 'down')}
                          disabled={idx === questions.length - 1}
                          title="Move down"
                          className="p-1 rounded text-gray-400 hover:text-gray-700 disabled:opacity-20 hover:bg-gray-100"
                        >
                          <ArrowDown className="h-3 w-3" />
                        </button>
                      </div>

                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-black text-gray-700 font-mono">#{q.question_number}</span>
                          <span className="text-sm font-bold text-gray-900 truncate">{q.title}</span>

                          {/* Status Badge */}
                          <span
                            className={`px-2 py-0.5 text-[9px] font-extrabold uppercase rounded-full border ${
                              isPub
                                ? 'bg-emerald-100 text-emerald-800 border-emerald-300'
                                : isApproved
                                ? 'bg-indigo-100 text-indigo-800 border-indigo-200'
                                : isSuperseded
                                ? 'bg-amber-100 text-amber-800 border-amber-300'
                                : q.status === 'COMPLETED'
                                ? 'bg-teal-100 text-teal-800 border-teal-300'
                                : q.status === 'GENERATED'
                                ? 'bg-sky-100 text-sky-800 border-sky-200'
                                : 'bg-gray-100 text-gray-700 border-gray-200'
                            }`}
                          >
                            {q.status}
                          </span>

                          <span className="px-2 py-0.5 text-[9px] font-semibold rounded-full bg-slate-100 text-slate-700 border border-slate-200 capitalize">
                            {q.difficulty}
                          </span>

                          {q.topic && (
                            <span className="px-2 py-0.5 text-[9px] font-semibold rounded-full bg-purple-50 text-purple-700 border border-purple-200">
                              {q.topic}
                            </span>
                          )}
                        </div>

                        <p className="text-xs text-gray-500 line-clamp-1">{q.description}</p>
                      </div>
                    </div>

                    {/* Right: Actions */}
                    <div className="flex items-center gap-1.5 shrink-0 self-end md:self-center">
                      <button
                        onClick={() => openInspector(q, false)}
                        title="View Full Details"
                        className="p-2 text-xs font-semibold rounded-lg text-slate-700 hover:bg-slate-100 border border-slate-200 transition-colors flex items-center gap-1"
                      >
                        <Eye className="h-3.5 w-3.5 text-slate-500" />
                        <span>Inspect</span>
                      </button>

                      <button
                        onClick={() => openInspector(q, true)}
                        title="Edit Question"
                        className="p-2 text-xs font-semibold rounded-lg text-slate-700 hover:bg-slate-100 border border-slate-200 transition-colors"
                      >
                        <Edit3 className="h-3.5 w-3.5 text-slate-500" />
                      </button>

                      {/* Approval / Publish Workflows */}
                      {q.status === 'GENERATED' || q.status === 'DRAFT' ? (
                        <button
                          onClick={() => handleApprove(q.id)}
                          className="px-2.5 py-1.5 text-xs font-bold rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200 transition-colors flex items-center gap-1"
                        >
                          <CheckCircle className="h-3.5 w-3.5 text-indigo-600" />
                          <span>Approve</span>
                        </button>
                      ) : null}

                      {isApproved ? (
                        <button
                          onClick={() => handlePublish(q.id)}
                          className="px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white transition-colors flex items-center gap-1 shadow-2xs"
                        >
                          <Send className="h-3.5 w-3.5" />
                          <span>Publish</span>
                        </button>
                      ) : isSuperseded ? (
                        <button
                          onClick={() => handlePublish(q.id)}
                          className="px-3 py-1.5 text-xs font-bold rounded-lg bg-amber-600 hover:bg-amber-700 text-white transition-colors flex items-center gap-1 shadow-2xs"
                          title="Reopen previous question"
                        >
                          <RotateCcw className="h-3 w-3" />
                          <span>Reopen</span>
                        </button>
                      ) : isPub ? (
                        <button
                          onClick={() => handleUnpublish(q.id)}
                          className="px-2.5 py-1.5 text-xs font-bold rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-300 transition-colors flex items-center gap-1"
                        >
                          <Pause className="h-3.5 w-3.5" />
                          <span>Unpublish</span>
                        </button>
                      ) : null}

                      {/* Delete (only allowed if not published) */}
                      {!isPub && (
                        <button
                          onClick={() => handleDelete(q.id)}
                          title="Delete draft question"
                          className="p-2 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded-lg transition-colors"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* AI Question Generation Modal */}
      {showGenerateModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 animate-fade-in backdrop-blur-xs">
          <div className="bg-white rounded-2xl max-w-md w-full p-6 shadow-2xl border border-gray-100 space-y-4">
            <div className="flex items-center justify-between pb-2 border-b border-gray-100">
              <div className="flex items-center gap-2">
                <Sparkles className="h-5 w-5 text-indigo-600" />
                <h3 className="text-sm font-bold text-gray-900">Generate AI Coding Questions</h3>
              </div>
              <button
                onClick={() => setShowGenerateModal(false)}
                className="text-gray-400 hover:text-gray-600"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleGenerateQuestions} className="space-y-4 text-xs">
              <div className="space-y-1">
                <label className="font-semibold text-gray-700 block">Difficulty</label>
                <select
                  value={genDifficulty}
                  onChange={(e) => setGenDifficulty(e.target.value as any)}
                  className="w-full rounded-lg border border-gray-300 p-2 text-xs bg-white text-gray-800"
                >
                  <option value="easy">Easy (Fundamentals & Arrays)</option>
                  <option value="medium">Medium (Data Structures & Algorithms)</option>
                  <option value="hard">Hard (Advanced Optimization & Edge Cases)</option>
                </select>
              </div>

              <div className="space-y-1">
                <label className="font-semibold text-gray-700 block">Focus Topics</label>
                <input
                  type="text"
                  value={genTopics}
                  onChange={(e) => setGenTopics(e.target.value)}
                  placeholder="e.g. Arrays, Trees, Dynamic Programming"
                  className="w-full rounded-lg border border-gray-300 p-2 text-xs text-gray-800"
                />
                <span className="text-[10px] text-gray-400">Comma-separated algorithmic themes.</span>
              </div>

              <div className="space-y-1">
                <label className="font-semibold text-gray-700 block">Number of Questions</label>
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={genCount}
                  onChange={(e) => setGenCount(Number(e.target.value))}
                  className="w-full rounded-lg border border-gray-300 p-2 text-xs text-gray-800"
                />
              </div>

              <div className="space-y-1">
                <label className="font-semibold text-gray-700 block">Custom Interviewer Prompt (Optional)</label>
                <textarea
                  value={genInstructions}
                  onChange={(e) => setGenInstructions(e.target.value)}
                  rows={2}
                  placeholder="e.g. Include real-world ecommerce scenario, emphasize memory efficiency"
                  className="w-full rounded-lg border border-gray-300 p-2 text-xs text-gray-800"
                />
              </div>

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-gray-100">
                <button
                  type="button"
                  onClick={() => setShowGenerateModal(false)}
                  disabled={isGenerating}
                  className="px-3 py-1.5 rounded-lg border border-gray-200 text-gray-600 font-semibold hover:bg-gray-50"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={isGenerating}
                  className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-bold inline-flex items-center gap-1.5 shadow-sm"
                >
                  {isGenerating ? (
                    <>
                      <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                      Generating...
                    </>
                  ) : (
                    <>
                      <Sparkles className="h-3.5 w-3.5" />
                      Generate
                    </>
                  )}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Question Inspector / Editor Modal */}
      {selectedQuestion && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 animate-fade-in backdrop-blur-xs">
          <div className="bg-white rounded-2xl max-w-3xl w-full max-h-[90vh] flex flex-col shadow-2xl border border-gray-100">
            {/* Modal Header */}
            <div className="p-4 border-b border-gray-200 flex items-center justify-between bg-slate-50 rounded-t-2xl">
              <div className="flex items-center gap-2">
                <FileCode className="h-5 w-5 text-indigo-600" />
                <h3 className="text-sm font-bold text-gray-900">
                  {isEditing ? 'Edit Question' : `Inspect Question #${selectedQuestion.question_number}`}
                </h3>
              </div>
              <div className="flex items-center gap-2">
                {!isEditing && (
                  <button
                    onClick={() => setIsEditing(true)}
                    className="px-2.5 py-1 text-xs font-semibold rounded-lg bg-white border border-gray-300 hover:bg-gray-50 text-gray-700 flex items-center gap-1"
                  >
                    <Edit3 className="h-3.5 w-3.5" />
                    Edit
                  </button>
                )}
                <button
                  onClick={() => {
                    setSelectedQuestion(null);
                    setIsEditing(false);
                  }}
                  className="text-gray-400 hover:text-gray-600"
                >
                  <X className="h-5 w-5" />
                </button>
              </div>
            </div>

            {/* Modal Body */}
            <div className="p-6 overflow-y-auto space-y-4 text-xs text-gray-800 flex-1">
              {isEditing ? (
                <div className="space-y-4">
                  <div className="space-y-1">
                    <label className="font-bold text-gray-700">Title</label>
                    <input
                      type="text"
                      value={editForm.title || ''}
                      onChange={(e) => setEditForm({ ...editForm, title: e.target.value })}
                      className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                    />
                  </div>

                  <div className="space-y-1">
                    <label className="font-bold text-gray-700">Description</label>
                    <textarea
                      rows={4}
                      value={editForm.description || ''}
                      onChange={(e) => setEditForm({ ...editForm, description: e.target.value })}
                      className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1">
                      <label className="font-bold text-gray-700">Difficulty</label>
                      <select
                        value={editForm.difficulty || 'medium'}
                        onChange={(e) => setEditForm({ ...editForm, difficulty: e.target.value })}
                        className="w-full p-2 border border-gray-300 rounded-lg text-xs bg-white"
                      >
                        <option value="easy">Easy</option>
                        <option value="medium">Medium</option>
                        <option value="hard">Hard</option>
                      </select>
                    </div>

                    <div className="space-y-1">
                      <label className="font-bold text-gray-700">Topic</label>
                      <input
                        type="text"
                        value={editForm.topic || ''}
                        onChange={(e) => setEditForm({ ...editForm, topic: e.target.value })}
                        className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                      />
                    </div>
                  </div>

                  <div className="space-y-1">
                    <label className="font-bold text-gray-700">Interviewer Evaluation Guidance / Rubric</label>
                    <textarea
                      rows={3}
                      value={editForm.evaluation_guidance || ''}
                      onChange={(e) => setEditForm({ ...editForm, evaluation_guidance: e.target.value })}
                      className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                    />
                  </div>
                </div>
              ) : (
                <div className="space-y-5">
                  <div>
                    <h4 className="text-base font-bold text-gray-900">{selectedQuestion.title}</h4>
                    <div className="flex items-center gap-2 mt-1">
                      <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-slate-100 text-slate-700 uppercase">
                        {selectedQuestion.difficulty}
                      </span>
                      {selectedQuestion.topic && (
                        <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-purple-50 text-purple-700">
                          {selectedQuestion.topic}
                        </span>
                      )}
                      <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-indigo-50 text-indigo-700">
                        Status: {selectedQuestion.status}
                      </span>
                    </div>
                  </div>

                  <div>
                    <h5 className="font-bold text-gray-700 mb-1">Description</h5>
                    <p className="text-xs text-gray-700 leading-relaxed whitespace-pre-wrap bg-slate-50 p-3 rounded-lg border border-slate-200">
                      {selectedQuestion.description}
                    </p>
                  </div>

                  {selectedQuestion.constraints && selectedQuestion.constraints.length > 0 && (
                    <div>
                      <h5 className="font-bold text-gray-700 mb-1">Constraints</h5>
                      <ul className="list-disc list-inside space-y-0.5 text-xs text-gray-600 bg-slate-50 p-3 rounded-lg border border-slate-200">
                        {selectedQuestion.constraints.map((c, i) => (
                          <li key={i}>{c}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* Examples */}
                  {selectedQuestion.examples && selectedQuestion.examples.length > 0 && (
                    <div>
                      <h5 className="font-bold text-gray-700 mb-1">Examples (Visible to Candidate)</h5>
                      <div className="space-y-2">
                        {selectedQuestion.examples.map((ex, i) => (
                          <div key={i} className="p-2.5 rounded-lg bg-slate-50 border border-slate-200 font-mono text-[11px] space-y-1">
                            <div><strong className="text-gray-500 font-sans">Input:</strong> {ex.input}</div>
                            <div><strong className="text-gray-500 font-sans">Output:</strong> {ex.output}</div>
                            {ex.explanation && (
                              <div className="text-gray-600 font-sans text-xs pt-1"><strong className="text-gray-500">Explanation:</strong> {ex.explanation}</div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Hidden Test Cases Indicator */}
                  {selectedQuestion.hidden_test_cases && selectedQuestion.hidden_test_cases.length > 0 && (
                    <div className="p-3 bg-amber-50 rounded-lg border border-amber-200 space-y-1">
                      <div className="flex items-center gap-1.5 font-bold text-amber-900">
                        <ShieldCheck className="h-4 w-4 text-amber-700" />
                        <span>Hidden Evaluation Test Cases ({selectedQuestion.hidden_test_cases.length})</span>
                      </div>
                      <p className="text-[11px] text-amber-800">
                        These test cases are strictly hidden from candidate inspection and used solely for scoring & verification.
                      </p>
                      <div className="space-y-1 pt-1 font-mono text-[10px]">
                        {selectedQuestion.hidden_test_cases.map((htc, i) => (
                          <div key={i} className="p-1.5 bg-white/70 rounded border border-amber-200">
                            Input: {htc.input} | Expected: {htc.expected_output}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Interviewer Evaluation Guidance */}
                  {selectedQuestion.evaluation_guidance && (
                    <div className="p-3 bg-indigo-50 rounded-lg border border-indigo-200 space-y-1">
                      <h5 className="font-bold text-indigo-950 flex items-center gap-1.5">
                        <Lightbulb className="h-4 w-4 text-indigo-700" />
                        Interviewer Evaluation Rubric (Private)
                      </h5>
                      <p className="text-xs text-indigo-900 leading-relaxed">
                        {selectedQuestion.evaluation_guidance}
                      </p>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Modal Footer */}
            <div className="p-4 border-t border-gray-200 flex items-center justify-between bg-slate-50 rounded-b-2xl">
              {isEditing ? (
                <div className="flex items-center gap-2 ml-auto">
                  <button
                    onClick={() => setIsEditing(false)}
                    disabled={isSavingEdit}
                    className="px-3 py-1.5 rounded-lg border border-gray-200 text-gray-700 font-semibold"
                  >
                    Cancel
                  </button>
                  <button
                    onClick={handleSaveEdit}
                    disabled={isSavingEdit}
                    className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-bold inline-flex items-center gap-1.5"
                  >
                    {isSavingEdit ? 'Saving...' : 'Save Changes'}
                  </button>
                </div>
              ) : (
                <div className="flex items-center justify-between w-full">
                  <div className="text-xs text-gray-500">
                    Created: {selectedQuestion.created_at ? new Date(selectedQuestion.created_at).toLocaleString() : 'N/A'}
                  </div>
                  <div className="flex items-center gap-2">
                    {selectedQuestion.status === 'APPROVED' ? (
                      <button
                        onClick={() => {
                          handlePublish(selectedQuestion.id);
                          setSelectedQuestion(null);
                        }}
                        className="px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white flex items-center gap-1"
                      >
                        <Send className="h-3.5 w-3.5" />
                        Publish to Candidate
                      </button>
                    ) : selectedQuestion.status === 'GENERATED' ? (
                      <button
                        onClick={() => {
                          handleApprove(selectedQuestion.id);
                          setSelectedQuestion(null);
                        }}
                        className="px-3 py-1.5 text-xs font-bold rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white flex items-center gap-1"
                      >
                        <CheckCircle className="h-3.5 w-3.5" />
                        Approve Question
                      </button>
                    ) : null}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
