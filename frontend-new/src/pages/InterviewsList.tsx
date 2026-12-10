import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, keepPreviousData } from '@tanstack/react-query';
import {
  Search,
  FileAudio,
  FileText,
  Calendar,
  Eye,
  FolderOpen,
  Briefcase,
  ExternalLink,
  Award,
  ChevronLeft,
  ChevronRight,
  X,
} from 'lucide-react';
import { listInterviews, downloadAuthenticatedMedia, fetchAuthenticatedAudioBlobUrl } from '../api/interview';
import type { InterviewSession, PaginatedInterviewsResponse, ListInterviewsParams } from '../types';
import type { AnalyticsDatePreset } from '../types/analytics';
import { useAuth } from '../context/AuthContext';
import { Card } from '../components/Card';
import { Button } from '../components/Button';
import { Badge } from '../components/Badge';
import { Skeleton } from '../components/Loader';
import { EmptyState } from '../components/EmptyState';
import { Modal } from '../components/Modal';
import { InterviewActivityAnalytics } from '../components/analytics/InterviewActivityAnalytics';
import { formatDateTimeIST, formatDateTimePartsIST } from '../utils/dateTime';


/**
 * Words that should NEVER appear as part of a candidate's valid name.
 * Any line or candidate segment containing these words is disqualified.
 */
const FORBIDDEN_NAME_WORDS = new Set([
  // Headers & section titles
  'curriculum',
  'vitae',
  'curriculumvitae',
  'cv',
  'resume',
  'profile',
  'profilesummary',
  'summary',
  'objective',
  'careerobjective',
  'about',
  'aboutme',
  'personal',
  'details',
  'personaldetails',
  'information',
  'info',
  'overview',
  'declaration',
  'reference',
  'references',
  'experience',
  'workexperience',
  'employment',
  'history',
  'education',
  'skill',
  'skills',
  'project',
  'projects',
  'certification',
  'certifications',
  'award',
  'awards',
  'achievement',
  'achievements',
  'publication',
  'publications',
  'hobby',
  'hobbies',
  'interest',
  'interests',
  'language',
  'languages',
  'biodata',

  // Contact fields & labels
  'email',
  'phone',
  'mobile',
  'tel',
  'telephone',
  'contact',
  'contactdetails',
  'contactinfo',
  'address',
  'location',
  'city',
  'country',
  'state',
  'zip',
  'postal',
  'gender',
  'dob',
  'birth',
  'nationality',

  // Common job roles & title keywords
  'engineer',
  'engineering',
  'developer',
  'development',
  'architect',
  'architecture',
  'designer',
  'design',
  'scientist',
  'science',
  'manager',
  'management',
  'analyst',
  'analytics',
  'consultant',
  'consulting',
  'programmer',
  'programming',
  'specialist',
  'administrator',
  'administration',
  'intern',
  'internship',
  'officer',
  'director',
  'lead',
  'leader',
  'leadership',
  'senior',
  'junior',
  'principal',
  'staff',
  'associate',
  'coder',
  'tester',
  'qa',
  'software',
  'hardware',
  'frontend',
  'backend',
  'fullstack',
  'stack',
  'product',
  'data',
  'devops',
  'cloud',
  'web',
  'marketing',
  'digitalmarketing',
  'seo',

  // Sentence words / verbs / resume filler
  'passionate',
  'seeking',
  'experienced',
  'motivated',
  'responsible',
  'dedicated',
  'driven',
  'enthusiastic',
  'proficient',
  'skilled',
  'years',
  'looking',
  'working',
  'worked',
  'specialized',
  'graduated',
  'student',
  'present',
  'current',
  'remote',
  'hybrid',
  'onsite',
  'page',
  'confidential',
  'with',
  'and',
  'for',
]);

// Matches URLs, social media links, domains, or protocols
const URL_OR_SOCIAL_REGEX = /(https?:\/\/|www\.|linkedin\.com|github\.com|behance|medium\.com|gitlab\.com|portfolio|\.github\.io|\.com|\.org|\.net|\.io|\.dev|\.ai)/i;

// Matches bullet points or list markers
const BULLET_REGEX = /[•*·#~✓✔]/;

// Regex patterns to immediately disqualify lines or candidate segments that match resume sections or job titles
const RESUME_HEADER_REGEX = /\b(curriculum|vitae|resume|biodata|bio-data|profile|summary|objective|overview|declaration|experience|education|skills|projects|certifications?|references?)\b/i;
const JOB_TITLE_REGEX = /\b(engineer|developer|architect|designer|scientist|manager|analyst|consultant|programmer|specialist|administrator|intern|coder|tester|director|lead|officer)\b/i;
const CONTACT_LABEL_REGEX = /\b(email|phone|mobile|tel|telephone|contact|address|location|linkedin|github)\b/i;

/**
 * Validates whether a candidate string looks like a person's name.
 *
 * Rules:
 * - Length between 2 and 35 characters.
 * - Allowed characters: alphabetic letters (including accented characters), spaces, apostrophes, hyphens, and periods.
 * - Must contain at least 2 alphabetic characters.
 * - Contains 1 to 4 words.
 * - Does not contain excessive or malformed punctuation (e.g. consecutive dashes, trailing hyphens).
 * - None of the constituent words match forbidden resume metadata, job titles, or contact labels.
 */
const isValidCandidateName = (candidate: string): boolean => {
  if (!candidate) return false;
  const trimmed = candidate.trim();

  // Rule 4: Must be between 2 and 35 characters
  if (trimmed.length < 2 || trimmed.length > 35) return false;

  // Rule 4: Allowed characters: letters (including accented/latin extended), spaces, apostrophes, hyphens, periods
  if (!/^[a-zA-ZÀ-ÿ\s.'-]+$/.test(trimmed)) return false;

  // Must contain at least 2 alphabetic characters
  const lettersOnly = trimmed.replace(/[^a-zA-ZÀ-ÿ]/g, '');
  if (lettersOnly.length < 2) return false;

  // Rule 3 & 4: Contain 1-4 words (split by whitespace)
  const words = trimmed.split(/\s+/).filter(Boolean);
  if (words.length < 1 || words.length > 4) return false;

  // No excessive or malformed punctuation
  if (/[-.']{2,}/.test(trimmed)) return false;
  if (/^[-']|[-']$/.test(trimmed)) return false;

  // Disqualify if the candidate string matches header, job title, or contact labels
  if (RESUME_HEADER_REGEX.test(trimmed)) return false;
  if (JOB_TITLE_REGEX.test(trimmed)) return false;
  if (CONTACT_LABEL_REGEX.test(trimmed)) return false;

  // Check sub-words (splitting on whitespace, hyphens, underscores, dots, or slashes)
  // This catches hyphenated headers like "CURRICULUM-VITAE", "BIO-DATA", "ABOUT-ME", etc.
  const subWords = trimmed.split(/[\s\-_/.]+/).filter(Boolean);
  for (const word of subWords) {
    const cleanWord = word.toLowerCase().replace(/[^a-z]/g, '');
    if (!cleanWord) continue;
    if (FORBIDDEN_NAME_WORDS.has(cleanWord)) {
      return false;
    }
  }

  return true;
};

/**
 * Enhanced heuristic-based candidate name extraction mechanism.
 *
 * Replaces simple first-line assumption with a robust scanner:
 * - Scans the first 20 non-empty trimmed lines.
 * - Skips resume metadata, headers, contact info, URLs, phone numbers, and job titles.
 * - Supports composite lines with delimiters like '|', '•', or ' - ' (e.g., "John Doe | Senior Engineer").
 * - Returns "Unknown Candidate" if no confident match is found.
 */
const extractCandidateName = (resumeText: string): string => {
  if (!resumeText || typeof resumeText !== 'string') {
    return 'Unknown Candidate';
  }

  // Rule 1: Parse resume text into non-empty trimmed lines
  const lines = resumeText
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0);

  if (lines.length === 0) {
    return 'Unknown Candidate';
  }

  // Rule 1: Inspect the first 15–20 non-empty lines
  const candidateLines = lines.slice(0, 20);

  for (const rawLine of candidateLines) {
    // Rule 3: Reject lines with bullet points
    if (BULLET_REGEX.test(rawLine)) {
      continue;
    }

    // Rule 2: Reject lines containing email addresses
    if (/@/.test(rawLine)) {
      continue;
    }

    // Rule 2: Reject lines containing URLs or social links
    if (URL_OR_SOCIAL_REGEX.test(rawLine)) {
      continue;
    }

    // Rule 2: Reject lines starting with or containing phone numbers / excessive digits
    if (/^(\+|\d{1,4}[\s-]?\(?\d{2,4}\)?)/.test(rawLine) || (rawLine.match(/\d/g) || []).length >= 4) {
      continue;
    }

    // Remove any trailing parenthetical info e.g. "John Doe (He/Him)"
    const cleanedLine = rawLine.replace(/\s*\([^)]*\)/g, '').trim();
    if (!cleanedLine) continue;

    // Check if the whole cleaned line is a valid candidate name
    if (isValidCandidateName(cleanedLine)) {
      return cleanedLine;
    }

    // Check delimited segments e.g. "John Doe | Software Engineer" or "Curriculum Vitae | John Doe"
    if (/[|,]|\s+-\s+/.test(cleanedLine)) {
      const segments = cleanedLine
        .split(/[|,]|\s+-\s+/)
        .map((s) => s.trim())
        .filter((s) => s.length > 0);

      for (const segment of segments) {
        if (isValidCandidateName(segment)) {
          return segment;
        }
      }
    }
  }

  // Rule 5: Confidence-Based Fallback
  return 'Unknown Candidate';
};

export const getInterviewerDisplayName = (session: InterviewSession): { name: string; isDetected: boolean } => {
  const ignoredNames = new Set([
    'appz meeting observer', 'mia', 'mia (ai)', 'appz interviewer',
    'observer', 'system', 'candidate', 'speaker 3', '0', '1', 'none', 'null'
  ]);

  if (session.interviewer && session.interviewer.trim()) {
    const trimmed = session.interviewer.trim();
    if (!ignoredNames.has(trimmed.toLowerCase()) && !/^\d+$/.test(trimmed)) {
      return { name: trimmed, isDetected: true };
    }
  }

  // Backup extraction from transcript if not already populated
  if (Array.isArray(session.transcript) && session.transcript.length > 0) {
    const candName = (session.candidate_name || extractCandidateName(session.resume)).toLowerCase();

    // 1. Look for explicit interviewer / assistant roles
    for (const item of session.transcript) {
      const spk = (item.speaker || item.speaker_name || '').trim();
      const role = (item.speaker_role || item.role || '').toLowerCase();
      if (
        spk &&
        !ignoredNames.has(spk.toLowerCase()) &&
        !/^\d+$/.test(spk) &&
        !spk.toLowerCase().startsWith('speaker') &&
        spk.toLowerCase() !== candName
      ) {
        if (role === 'interviewer' || role === 'assistant') {
          return { name: spk, isDetected: true };
        }
      }
    }

    // 2. Look for non-candidate human speakers
    for (const item of session.transcript) {
      const spk = (item.speaker || item.speaker_name || '').trim();
      const role = (item.speaker_role || item.role || '').toLowerCase();
      if (
        spk &&
        !ignoredNames.has(spk.toLowerCase()) &&
        !/^\d+$/.test(spk) &&
        !spk.toLowerCase().startsWith('speaker') &&
        spk.toLowerCase() !== candName &&
        role !== 'candidate'
      ) {
        return { name: spk, isDetected: true };
      }
    }
  }

  return { name: 'Not detected yet', isDetected: false };
};

export const InterviewsList: React.FC = () => {
  const navigate = useNavigate();
  const { user } = useAuth();
  const isAdmin = user?.role === 'ADMIN' || user?.role === 'SUPERADMIN';
  const [currentPage, setCurrentPage] = useState(1);
  const pageSize = 20;
  const [searchQuery, setSearchQuery] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [selectedSession, setSelectedSession] = useState<InterviewSession | null>(null);

  // App timezone for date boundaries
  const appTimezone = useMemo(() => {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Kolkata';
    } catch {
      return 'Asia/Kolkata';
    }
  }, []);

  // Filter state synchronized with InterviewActivityAnalytics
  const [filterState, setFilterState] = useState<{
    preset: AnalyticsDatePreset;
    startDate?: string;
    endDate?: string;
    userId?: string;
  }>({
    preset: 'all_time',
    userId: 'all',
  });

  const handleAnalyticsFilterChange = useCallback((newFilters: {
    preset: AnalyticsDatePreset;
    startDate?: string;
    endDate?: string;
    userId?: string;
  }) => {
    setFilterState((prev) => {
      const isSame =
        prev.preset === newFilters.preset &&
        prev.startDate === newFilters.startDate &&
        prev.endDate === newFilters.endDate &&
        prev.userId === newFilters.userId;
      if (isSame) return prev;
      setCurrentPage(1);
      return newFilters;
    });
  }, []);

  // Debounce search query by 300ms and synchronize currentPage reset in the same tick
  useEffect(() => {
    const handler = setTimeout(() => {
      const trimmed = searchQuery.trim();
      setDebouncedSearch((prev) => {
        if (prev !== trimmed) {
          setCurrentPage(1);
          return trimmed;
        }
        return prev;
      });
    }, 300);
    return () => clearTimeout(handler);
  }, [searchQuery]);


  // Active filters indicator
  const hasActiveFilters =
    filterState.preset !== 'all_time' ||
    Boolean(filterState.userId && filterState.userId !== 'all');

  const interviewsQueryKey = useMemo(() => {
    if (!hasActiveFilters) {
      return ['interviews', currentPage, pageSize, debouncedSearch];
    }
    return [
      'interviews',
      currentPage,
      pageSize,
      debouncedSearch,
      filterState.preset,
      filterState.startDate,
      filterState.endDate,
      filterState.userId,
    ];
  }, [hasActiveFilters, currentPage, pageSize, debouncedSearch, filterState]);

  // Load interviews using TanStack Query
  const {
    data: paginationData,
    isLoading,
    isFetching,
    isPlaceholderData,
    error,
    refetch,
  } = useQuery<PaginatedInterviewsResponse>({
    queryKey: interviewsQueryKey,
    queryFn: () => {
      const params: ListInterviewsParams = {
        page: currentPage,
        limit: pageSize,
        search: debouncedSearch || undefined,
      };
      if (filterState.preset && filterState.preset !== 'all_time') {
        params.preset = filterState.preset;
        params.timezone = appTimezone;
      }
      if (filterState.startDate) {
        params.start_date = filterState.startDate;
      }
      if (filterState.endDate) {
        params.end_date = filterState.endDate;
      }
      if (filterState.userId && filterState.userId !== 'all') {
        params.user_id = filterState.userId;
      }
      return listInterviews(params);
    },
    refetchInterval: 10000, // 10-second polling interval
    staleTime: 10000,
    placeholderData: keepPreviousData,
  });

  // Extract sessions safely supporting both paginated envelope and legacy array fallback
  const sessions: InterviewSession[] = Array.isArray(paginationData)
    ? paginationData
    : (paginationData?.items || []);

  const total = paginationData?.total ?? sessions.length;
  const totalPages = paginationData?.total_pages ?? (total > 0 ? Math.ceil(total / pageSize) : 0);

  // Prevent placeholder data from a previous page being labeled as belonging to the newly requested page
  const displayedPage = isPlaceholderData && paginationData?.page
    ? paginationData.page
    : currentPage;

  // If a search or deletion results in fewer pages than current page, recover safely
  useEffect(() => {
    if (totalPages === 0 && currentPage !== 1) {
      setCurrentPage(1);
    } else if (totalPages > 0 && currentPage > totalPages) {
      setCurrentPage(totalPages);
    }
  }, [totalPages, currentPage]);

  const formatDate = (isoString: string | null): string => {
    return formatDateTimeIST(isoString, 'Date unknown');
  };

  const formatDateTimeParts = (isoString: string | null): { date: string; time: string } => {
    return formatDateTimePartsIST(isoString);
  };

  return (
    <div className="space-y-6">
      {/* Header section */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl font-bold text-primary">Interviews & Meetings Directory</h1>
            {!isAdmin && (
              <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-blue-100 text-blue-800 border border-blue-200">
                My Organized Meetings
              </span>
            )}
          </div>
          <p className="text-sm text-muted-gray mt-1">
            {isAdmin
              ? 'Complete company directory of meetings observed by Appz Meeting Observer across all organizers.'
              : 'Access your organized meeting observer logs, audio recordings, and evaluation dossiers.'}
          </p>
        </div>
      </div>

      {/* Interview Activity Analytics Section */}
      <InterviewActivityAnalytics onFilterChange={handleAnalyticsFilterChange} />

      {/* Filter and search bar */}
      <div className="flex items-center gap-3">
        <div className="relative flex-1 max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-gray" />
          <input
            type="text"
            placeholder="Search by candidate, session ID, interviewer, or organizer..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="flex h-10 w-full rounded-lg border border-border-gray bg-white pl-9 pr-8 py-2 text-sm text-primary placeholder:text-muted-gray focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => {
                setSearchQuery('');
                setDebouncedSearch('');
                setCurrentPage(1);
              }}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-gray hover:text-primary p-0.5 rounded cursor-pointer"
              aria-label="Clear search"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {/* Content */}
      {isLoading ? (
        <div className="space-y-4">
          {[1, 2, 3].map((n) => (
            <Card key={n} className="flex flex-col gap-3">
              <Skeleton className="h-4 w-1/4" />
              <Skeleton className="h-3 w-1/2" />
              <Skeleton className="h-8 w-full" />
            </Card>
          ))}
        </div>
      ) : error && !paginationData ? (
        <div className="p-6 text-center border border-red-200 bg-red-50 rounded-lg text-sm text-red-700">
          Failed to fetch session records. Please verify the backend is running.
        </div>
      ) : sessions.length === 0 ? (
        <EmptyState
          title={
            debouncedSearch || filterState.preset !== 'all_time' || (isAdmin && filterState.userId !== 'all')
              ? 'No matching records'
              : 'No meeting sessions'
          }
          description={
            debouncedSearch
              ? `We couldn't find any session matching "${debouncedSearch}". Try adjusting your keywords.`
              : filterState.preset !== 'all_time' || (isAdmin && filterState.userId !== 'all')
                ? 'No interview sessions match the selected filters. Try choosing a different date range or user.'
                : isAdmin
                  ? 'No meeting observer sessions have been recorded yet.'
                  : 'You haven\'t launched any meeting observer sessions yet. Launch one to see it listed here.'
          }
          actionLabel={debouncedSearch || filterState.preset !== 'all_time' || (isAdmin && filterState.userId !== 'all') ? undefined : 'Launch Meeting Observer'}
          onAction={debouncedSearch || filterState.preset !== 'all_time' || (isAdmin && filterState.userId !== 'all') ? undefined : () => navigate('/meeting-observer')}
          icon={<FolderOpen className="h-6 w-6" />}
        />
      ) : (
        <div className="space-y-4">
          {error && paginationData && (
            <div className="p-3 text-xs bg-red-50 text-red-700 border border-red-200 rounded-lg flex items-center justify-between">
              <span>Failed to refresh records. Showing previously cached data.</span>
              <Button variant="outline" size="sm" onClick={() => refetch()} className="h-6 text-xs px-2">
                Retry
              </Button>
            </div>
          )}
          <div className={`border border-border-gray rounded-lg overflow-hidden bg-white ${isFetching && isPlaceholderData ? 'opacity-70 transition-opacity' : ''}`}>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[980px] text-left border-collapse table-fixed">
                <thead>
                  <tr className="border-b border-border-gray bg-secondary text-xs font-semibold text-primary">
                    <th className="px-3 py-3 w-[15%] whitespace-nowrap">Candidate Name</th>
                    <th className="px-2 py-3 w-[9%] whitespace-nowrap">Session ID</th>
                    <th className="px-3 py-3 w-[13%] whitespace-nowrap">Interviewer</th>
                    <th className="px-3 py-3 w-[14%] whitespace-nowrap">Organizer</th>
                    <th className="px-3 py-3 w-[11%] whitespace-nowrap">Date & Time</th>
                    <th className="px-2.5 py-3 w-[16%] whitespace-nowrap">Status</th>
                    <th className="px-3 py-3 w-[22%] text-right whitespace-nowrap">Actions</th>
                  </tr>
                </thead>
              <tbody className="divide-y border-border-gray text-sm">
                {sessions.map((session) => {
                  const interviewerInfo = getInterviewerDisplayName(session);
                  const { date, time } = formatDateTimeParts(session.timestamp);
                  return (
                    <tr key={session.session_id} className="hover:bg-secondary/40 transition-colors">
                      <td className="px-3 py-3 font-medium text-primary truncate" title={session.candidate_name || extractCandidateName(session.resume)}>
                        {session.candidate_name || extractCandidateName(session.resume)}
                      </td>
                      <td className="px-2 py-3 font-mono text-xs text-muted-gray whitespace-nowrap">
                        {session.session_id.substring(0, 8)}...
                      </td>
                      <td className="px-3 py-3 text-xs text-primary truncate">
                        {interviewerInfo.isDetected ? (
                          <span
                            className="inline-flex items-center max-w-full px-2 py-0.5 rounded text-xs font-medium bg-slate-100 text-slate-800 border border-slate-200 truncate"
                            title={interviewerInfo.name}
                          >
                            <span className="truncate">{interviewerInfo.name}</span>
                          </span>
                        ) : (
                          <span
                            className="text-muted-gray text-xs italic truncate block"
                            title={session.transcript && session.transcript.length > 0 ? "—" : "Not detected yet"}
                          >
                            {session.transcript && session.transcript.length > 0 ? "—" : "Not detected yet"}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-3 text-xs text-muted-gray truncate" title={session.organizer_email || session.organizer || 'Unknown'}>
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span className="w-1.5 h-1.5 rounded-full bg-blue-500 shrink-0" />
                          <span className="truncate">{session.organizer_email || session.organizer || 'Unknown'}</span>
                        </div>
                      </td>
                      <td className="px-3 py-3 text-xs whitespace-nowrap">
                        <div className="flex flex-col">
                          <span className="font-medium text-primary leading-tight">{date}</span>
                          {time && (
                            <span className="text-muted-gray text-[11px] leading-tight flex items-center gap-1">
                              <Calendar className="h-3 w-3 shrink-0" />
                              {time}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-2.5 py-3 overflow-hidden align-middle">
                        <div className="flex flex-col items-start gap-1 min-w-0 max-w-full">
                          {session.is_ongoing ? (
                            <Badge variant="ongoing">ONGOING</Badge>
                          ) : session.transcript.length > 0 ? (
                            <Badge variant="success">Completed</Badge>
                          ) : (
                            <Badge variant="warning">No Transcript</Badge>
                          )}
                          {(session.is_shared || session.access_role === 'CO_INTERVIEWER') && (
                            <span
                              className="inline-flex items-center gap-1 max-w-full px-2 py-0.5 rounded text-[11px] font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200 whitespace-nowrap overflow-hidden"
                              title="Shared • Co-Interviewer"
                            >
                              <span className="shrink-0">Shared</span>
                              <span className="hidden xl:inline text-indigo-400 shrink-0" aria-hidden="true">•</span>
                              <span className="hidden xl:inline font-medium truncate">Co-Interviewer</span>
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-3 py-3 text-right whitespace-nowrap overflow-hidden">
                        {session.is_ongoing ? (
                          <div className="flex items-center justify-end gap-1.5 min-w-0">
                            <span
                              className="inline-flex items-center text-xs font-medium text-amber-700 bg-amber-50 border border-amber-200/80 px-2.5 py-1 rounded-md select-none truncate"
                              title="Live interview in progress"
                            >
                              Live interview in progress
                            </span>
                            <Button
                              variant="primary"
                              size="sm"
                              className="px-2.5 py-1 text-xs shrink-0"
                              onClick={() => navigate(`/copilots/${session.session_id}`)}
                            >
                              Join Live
                            </Button>
                          </div>
                        ) : (
                          <div className="flex items-center justify-end gap-1.5">
                            <Button
                              variant="outline"
                              size="sm"
                              className="px-2.5 py-1 text-xs shrink-0"
                              onClick={() => setSelectedSession(session)}
                            >
                              <Eye className="h-3.5 w-3.5 mr-1" />
                              View
                            </Button>
                            <Button
                              variant="primary"
                              size="sm"
                              className="px-2.5 py-1 text-xs shrink-0"
                              onClick={() => navigate(`/copilots/${session.session_id}`)}
                            >
                              <FileText className="h-3.5 w-3.5 mr-1" />
                              Results
                            </Button>
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            </div>
          </div>

          {/* Pagination Controls */}
          {total > 0 && (
            <div className="flex flex-col sm:flex-row items-center justify-between gap-4 py-3 px-1 border-t border-border-gray text-xs text-muted-gray">
              <div>
                <span>
                  Showing <span className="font-medium text-primary">{Math.min((displayedPage - 1) * pageSize + 1, total)}</span> to{' '}
                  <span className="font-medium text-primary">{Math.min(displayedPage * pageSize, total)}</span> of{' '}
                  <span className="font-medium text-primary">{total}</span> interviews
                </span>
              </div>

              <div className="flex items-center gap-2">
                <span className="mr-2">
                  Page <span className="font-medium text-primary">{displayedPage}</span> of{' '}
                  <span className="font-medium text-primary">{Math.max(totalPages, 1)}</span>
                  {isFetching && isPlaceholderData && (
                    <span className="ml-1.5 text-xs text-muted-gray italic">(Loading...)</span>
                  )}
                </span>

                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setCurrentPage((prev) => Math.max(prev - 1, 1))}
                  disabled={currentPage <= 1 || isFetching}
                  className="h-8 px-2.5"
                  aria-label="Previous Page"
                >
                  <ChevronLeft className="h-4 w-4 mr-1" />
                  Previous
                </Button>

                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setCurrentPage((prev) => Math.min(prev + 1, totalPages))}
                  disabled={currentPage >= totalPages || totalPages === 0 || isFetching}
                  className="h-8 px-2.5"
                  aria-label="Next Page"
                >
                  Next
                  <ChevronRight className="h-4 w-4 ml-1" />
                </Button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Transcript Detail Modal */}
      {selectedSession && (
        <Modal
          isOpen={!!selectedSession}
          onClose={() => setSelectedSession(null)}
          title={`Interview Record - ${extractCandidateName(selectedSession.resume)}`}
          size="lg"
          footer={
            <div className="flex w-full justify-between items-center">
              <span className="text-xs text-muted-gray font-mono">
                ID: {selectedSession.session_id}
              </span>
              <div className="flex gap-2">
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => navigate(`/copilots/${selectedSession.session_id}`)}
                >
                  <ExternalLink className="h-3.5 w-3.5 mr-1.5" />
                  Open Full Dossier
                </Button>
                <button
                  type="button"
                  onClick={() => downloadAuthenticatedMedia(selectedSession.session_id, 'resume', 'resume')}
                  className="inline-flex items-center justify-center font-medium rounded-lg transition-colors border border-border-gray bg-white text-primary hover:bg-secondary px-3 py-1.5 text-xs"
                >
                  <FileText className="h-3.5 w-3.5 mr-1.5" />
                  Download Resume
                </button>
                <button
                  type="button"
                  onClick={() => downloadAuthenticatedMedia(selectedSession.session_id, 'recording', 'recording.wav')}
                  className="inline-flex items-center justify-center font-medium rounded-lg transition-colors border border-border-gray bg-white text-primary hover:bg-secondary px-3 py-1.5 text-xs"
                >
                  <FileAudio className="h-3.5 w-3.5 mr-1.5" />
                  Download Audio
                </button>
              </div>
            </div>
          }
        >
          <div className="space-y-6">
            {/* Metadata segment */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 border-b border-border-gray pb-4 text-sm">
              <div>
                <span className="block font-semibold text-primary">Candidate Name</span>
                <span className="text-muted-gray">{selectedSession.candidate_name || extractCandidateName(selectedSession.resume)}</span>
              </div>
              <div>
                <span className="block font-semibold text-primary">Interviewer</span>
                <span className="text-muted-gray">
                  {selectedSession && getInterviewerDisplayName(selectedSession).isDetected
                    ? getInterviewerDisplayName(selectedSession).name
                    : "—"}
                </span>
              </div>
              <div>
                <span className="block font-semibold text-primary">Organizer</span>
                <span className="text-muted-gray truncate block" title={selectedSession.organizer_email || selectedSession.organizer || 'Unknown'}>
                  {selectedSession.organizer_email || selectedSession.organizer || 'Unknown'}
                </span>
              </div>
              <div>
                <span className="block font-semibold text-primary">Conducted on</span>
                <span className="text-muted-gray">{formatDate(selectedSession.timestamp)}</span>
              </div>
            </div>

            {/* Audio Playback & Resume View */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 border-b border-border-gray pb-4">
              {/* Audio Player */}
              <div>
                <span className="block font-semibold text-primary text-sm mb-2">
                  <FileAudio className="inline h-3.5 w-3.5 mr-1.5 -mt-0.5" />
                  Interview Recording
                </span>
                <button
                  type="button"
                  onClick={async (e) => {
                    const container = e.currentTarget.parentElement;
                    const audio = container?.querySelector('audio');
                    if (audio && !audio.dataset.loaded) {
                      const blobUrl = await fetchAuthenticatedAudioBlobUrl(selectedSession.session_id);
                      audio.src = blobUrl;
                      audio.dataset.loaded = 'true';
                      audio.play().catch(() => {});
                    }
                  }}
                  className="text-xs text-primary underline mb-1 block"
                >
                  Load Recording
                </button>
                <audio
                  controls
                  preload="none"
                  className="w-full h-10 rounded-lg"
                >
                  Your browser does not support the audio element.
                </audio>
              </div>

              {/* View Resume */}
              <div>
                <span className="block font-semibold text-primary text-sm mb-2">
                  <FileText className="inline h-3.5 w-3.5 mr-1.5 -mt-0.5" />
                  Candidate Resume
                </span>
                <button
                  type="button"
                  onClick={() => downloadAuthenticatedMedia(selectedSession.session_id, 'resume', 'resume', true)}
                  className="inline-flex items-center justify-center font-medium rounded-lg transition-colors border border-border-gray bg-white text-primary hover:bg-secondary px-4 py-2 text-sm w-full"
                >
                  <Eye className="h-3.5 w-3.5 mr-1.5" />
                  View Resume
                </button>
              </div>
            </div>

            {/* Job Description (JD) */}
            <div className="border-b border-border-gray pb-4">
              <span className="block font-semibold text-primary text-sm mb-2">
                <Briefcase className="inline h-3.5 w-3.5 mr-1.5 -mt-0.5" />
                Job Description (JD)
              </span>
              {selectedSession.jd ? (
                <div className="p-3 rounded-lg text-xs bg-secondary/50 border border-border-gray text-primary max-h-36 overflow-y-auto whitespace-pre-wrap font-mono leading-relaxed">
                  {selectedSession.jd}
                </div>
              ) : (
                <div className="text-xs text-muted-gray italic bg-secondary p-3 rounded-lg border border-border-gray">
                  No Job Description recorded for this session.
                </div>
              )}
            </div>

            {/* Final Report Preview / Dossier Link */}
            <div className="border-b border-border-gray pb-4">
              <span className="block font-semibold text-primary text-sm mb-2">
                <Award className="inline h-3.5 w-3.5 mr-1.5 -mt-0.5 text-primary" />
                Final Evaluation Report
              </span>
              {selectedSession.final_report ? (
                <div className="p-4 rounded-lg bg-secondary/60 border border-border-gray text-xs space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-primary uppercase text-[11px] tracking-wider">Persisted Dossier Available</span>
                    <button
                      onClick={() => navigate(`/copilots/${selectedSession.session_id}`)}
                      className="inline-flex items-center gap-1 font-bold text-primary hover:underline"
                    >
                      View Full Dossier <ExternalLink className="h-3 w-3" />
                    </button>
                  </div>
                  {selectedSession.final_report.intelligence?.covered_skills?.length > 0 && (
                    <div>
                      <span className="text-[10px] font-bold text-muted-gray uppercase block mb-1">Covered Skills:</span>
                      <div className="flex flex-wrap gap-1">
                        {selectedSession.final_report.intelligence.covered_skills.map((s: string, i: number) => (
                          <span key={i} className="px-2 py-0.5 bg-green-50 text-green-700 border border-green-200 rounded text-[10px] font-semibold">
                            {s}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                  {selectedSession.final_report.assistance?.interview_notes?.length > 0 && (
                    <div>
                      <span className="text-[10px] font-bold text-muted-gray uppercase block mb-1">Key Observer Notes:</span>
                      <p className="text-muted-gray italic leading-relaxed line-clamp-2">
                        {selectedSession.final_report.assistance.interview_notes[0]}
                      </p>
                    </div>
                  )}
                </div>
              ) : (
                <div className="p-3 rounded-lg bg-secondary/40 border border-border-gray text-xs text-muted-gray flex items-center justify-between">
                  <span>Report not finalized yet for this session.</span>
                  <button
                    onClick={() => navigate(`/copilots/${selectedSession.session_id}`)}
                    className="font-bold text-primary hover:underline flex items-center gap-1 text-xs"
                  >
                    Open Session <ExternalLink className="h-3 w-3" />
                  </button>
                </div>
              )}
            </div>

            {/* Transcript list */}
            <div>
              <h4 className="font-semibold text-primary mb-3">Interview Transcript</h4>
              {selectedSession.transcript.length === 0 ? (
                <div className="text-sm text-muted-gray italic bg-secondary p-4 rounded-lg">
                  No conversation logs recorded for this session.
                </div>
              ) : (
                <div className="space-y-3.5 max-h-[40vh] overflow-y-auto pr-2">
                  {selectedSession.transcript.map((entry, index) => {
                    const isAI = entry.role === 'assistant' || entry.speaker === 'Interviewer';
                    const speakerLabel = isAI
                      ? '🤖 Appz Interviewer'
                      : entry.speaker
                        ? `🗣️ ${entry.speaker}`
                        : '🗣️ Candidate';
                    return (
                      <div
                        key={index}
                        className={`p-3 rounded-lg text-sm border ${isAI
                            ? 'bg-secondary border-border-gray'
                            : 'bg-primary/5 border-primary/10'
                          }`}
                      >
                        <span className="block font-semibold text-xs text-primary mb-1">
                          {speakerLabel}
                        </span>
                        <p className="text-primary leading-relaxed">{entry.text}</p>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
};
