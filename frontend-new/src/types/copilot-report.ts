export interface HolisticDimension {
  score: number;
  summary: string;
}

export interface HolisticCompetencyDimensions {
  technical_depth?: HolisticDimension;
  practical_experience?: HolisticDimension;
  problem_solving?: HolisticDimension;
  communication_clarity?: HolisticDimension;
}

export interface HolisticCompetency {
  score: number;
  dimensions: HolisticCompetencyDimensions;
}

export interface QuestionAnalysisItem {
  pair_id?: string;
  qa_id: string;
  question: string;
  answer: string;
  accuracy_score: number | null;
  observations?: string;
}

export interface JDAnalysis {
  covered_skills?: string[];
  remaining_skills?: string[];
  summary?: string;
}

export interface ResumeValidation {
  verified_projects?: string[];
  unverified_projects?: string[];
  summary?: string;
}

export interface ExecutiveSummary {
  overall_score: number | null;
  qa_accuracy_average: number | null;
  holistic_competency_score: number | null;
  qa_evaluated_count?: number;
  score_status?: 'complete' | 'insufficient_evidence' | string;
}

export interface EvidenceData {
  transcript?: any[];
  confirmed_qa_pairs?: any[];
}

export interface TechnicalCodingReportSessionSummary {
  coding_round_status: string;
  question_title?: string | null;
  problem_description?: string | null;
  programming_language?: string | null;
  submission_attempts_count: number;
  latest_submission_status?: string | null;
}

export interface TechnicalCodingReportDeterministicEvaluation {
  deterministic_score?: number | null;
  total_test_cases: number;
  passed_test_cases: number;
  failed_test_cases: number;
  visible_tests_passed: number;
  visible_tests_total: number;
  hidden_tests_passed: number;
  hidden_tests_total: number;
  grading_status?: string | null;
}

export interface TechnicalCodingReportQualitativeEvaluation {
  evaluation_status: string;
  overall_score?: number | null;
  problem_solving_score?: number | null;
  code_quality_score?: number | null;
  time_complexity_score?: number | null;
  space_complexity_score?: number | null;
  best_practices_score?: number | null;
  time_complexity_analysis?: string | null;
  space_complexity_analysis?: string | null;
  strengths?: string[];
  areas_for_improvement?: string[];
  feedback?: string | null;
  error?: string | null;
}

export interface TechnicalCodingReportSubmissionHistoryItem {
  submission_id: string;
  question_id?: string | null;
  question_number?: number | null;
  submission_number: number;
  submitted_at?: string | null;
  programming_language: string;
  source_code: string;
  status: string;
  execution_status?: string | null;
  grading_status?: string | null;
  deterministic_score?: number | null;
  total_test_cases: number;
  passed_test_cases: number;
  failed_test_cases: number;
  visible_tests_passed: number;
  visible_tests_total: number;
  hidden_tests_passed: number;
  hidden_tests_total: number;
  evaluation_status?: string | null;
  overall_qualitative_score?: number | null;
}

export interface TechnicalCodingReportQuestionSummary {
  question_id: string;
  question_number: number;
  title: string;
  description: string;
  difficulty: string;
  programming_language?: string | null;
  status: string;
}

export interface TechnicalCodingReportLatestSubmission {
  submission_id: string;
  question_id?: string | null;
  question_number?: number | null;
  submission_number: number;
  submitted_at?: string | null;
  programming_language: string;
  source_code: string;
  status: string;
  execution_status?: string | null;
  grading_status?: string | null;
  deterministic_score?: number | null;
}

export interface TechnicalCodingReportSelectedSubmission {
  submission_id: string;
  question_id?: string | null;
  question_number?: number | null;
  submission_number: number;
  submitted_at?: string | null;
  programming_language: string;
  source_code: string;
  is_latest?: boolean;
  selection_reason?: string | null;
}

export interface TechnicalCodingReportQuestionAssessment {
  question_id: string;
  question_number: number;
  question_title: string;
  problem_description?: string | null;
  difficulty?: string | null;
  language?: string | null;
  status: string;
  attempts_count: number;
  question_score?: number | null;
  latest_submission?: TechnicalCodingReportLatestSubmission | null;
  selected_submission?: TechnicalCodingReportSelectedSubmission | null;
  submission_history: TechnicalCodingReportSubmissionHistoryItem[];
  deterministic_evaluation?: TechnicalCodingReportDeterministicEvaluation;
  qualitative_evaluation: TechnicalCodingReportQualitativeEvaluation;
}

export interface TechnicalCodingReportResponse {
  has_technical_coding: boolean;
  session_id: string;
  coding_round_status: string;
  coding_round_score?: number | null;
  session_summary: TechnicalCodingReportSessionSummary;
  deterministic_evaluation?: TechnicalCodingReportDeterministicEvaluation;
  qualitative_evaluation: TechnicalCodingReportQualitativeEvaluation;
  latest_submission?: TechnicalCodingReportLatestSubmission | null;
  selected_submission?: TechnicalCodingReportSelectedSubmission | null;
  submissions: TechnicalCodingReportSubmissionHistoryItem[];
  questions: TechnicalCodingReportQuestionSummary[];
  question_reports?: TechnicalCodingReportQuestionAssessment[] | null;
  sessions?: TechnicalCodingReportResponse[] | null;
}

export interface CopilotFinalReport {
  session_id: string;
  evaluated_at?: string;
  is_finalized: boolean;
  executive_summary?: ExecutiveSummary;
  holistic_competency?: HolisticCompetency | null;
  qa_accuracy_average: number | null;
  overall_score: number | null;
  qa_evaluated_count?: number;
  total_qa_pairs?: number;
  scoring_formula?: string;
  confirmed_qa_pairs?: QuestionAnalysisItem[];
  question_analysis?: QuestionAnalysisItem[];
  strengths?: string[];
  development_areas?: string[];
  jd_analysis?: JDAnalysis;
  resume_validation?: ResumeValidation;
  conversation_summary?: string;
  observer_notes?: string[];
  evidence?: EvidenceData;
  transcript?: any[];
  intelligence?: any;
  assistance?: any;
  technical_coding?: TechnicalCodingReportResponse | null;
  error?: string;
}
