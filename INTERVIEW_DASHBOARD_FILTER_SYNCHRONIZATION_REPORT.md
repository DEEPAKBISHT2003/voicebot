# Technical Report: Interview Dashboard Filter Synchronization

## 1. Executive Summary

On the **Interview & Meetings Directory** dashboard (`/interviews`), users observed a critical synchronization defect:
Changing either the **Track For** (user filter) or **Date Range** (preset or custom date boundaries) successfully updated the top summary metrics (**Total Interviews** and **Total Interview Duration**), but the interview directory table below continued to render records from the previous or unfiltered dataset.

This investigation confirmed that:
1. **Frontend Isolation:** The filter controls (`Track For` and `Date Range`) were entirely encapsulated within `<InterviewActivityAnalytics />` as private React state. The parent directory component `<InterviewsList />` had no awareness of filter changes, maintained no filter state, and invoked `listInterviews({ page, limit, search })` without filter criteria.
2. **Backend API Parameter Omission:** The table listing endpoint `GET /api/interviews` (`list_interviews`) did not accept `preset`, `start_date`, `end_date`, `user_id`, or `timezone`. Furthermore, the unified database repository query (`query_unified_page`) only filtered by `user_id` when `is_admin=False`, ignoring user filtering when an administrator explicitly selected a specific user, and lacked any date range filtering.
3. **Synchronization Resolution:** A unified filtering pipeline was implemented. Filter changes in `<InterviewActivityAnalytics />` now trigger an `onFilterChange` callback that synchronizes with `<InterviewsList />`. The table query key includes the active filters, automatically resets the table to page 1, and passes normalized filter parameters to `GET /api/interviews`. The backend now enforces identical RBAC, target user filtering, and timezone-aware boundary calculation `[start_utc, end_utc)` across both summary metrics and directory table queries.

All 21 backend unit tests and 32 frontend Vitest tests passed with 100% success.

---

## 2. Root Cause Analysis

### A. Frontend Root Causes
1. **State Encapsulation:** `<InterviewActivityAnalytics />` managed `selectedPreset`, `customStartDate`, `customEndDate`, `appliedCustomRange`, and `selectedUserId` via private `useState`. It invoked `fetchInterviewSummary(queryParams)` on change, but provided no callback or prop interface to propagate selections to the parent directory table.
2. **Unparameterized Directory Query:** In `<InterviewsList />`, the `useQuery` queryKey was `['interviews', currentPage, pageSize, debouncedSearch]`, and `listInterviews` only accepted `page`, `limit`, and `search`. Filter changes in the analytics header never triggered a re-fetch of the directory table.
3. **Stale/Unsynchronized Empty State:** When a filter returned 0 records, the empty state did not account for active filters and only checked `debouncedSearch`.

### B. Backend API Root Causes
1. **Missing Query Parameters on `/interviews`:** In `services/interview/src/api/interviews.py`, `list_interviews` accepted only `page`, `limit`, `offset`, and `search`. Any filter parameters sent by clients were ignored.
2. **Repository Date Filter Omission:** In `services/interview/src/repositories/postgres_repository.py`, `query_unified_page` built SQL WHERE clauses exclusively for `search` and non-admin user scoping. It lacked date range filtering against `COALESCE(meeting_started_at, timestamp)` and bypassed user filtering when `is_admin=True`.
3. **SQLite DateTime Representation Discrepancy:** In SQLite, Tortoise ORM stores timestamps as strings with a space delimiter (`YYYY-MM-DD HH:MM:SS.ffffff+00:00`). Using `.isoformat()` (which contains a `T` delimiter) caused string comparison failures in SQLite (`' ' < 'T'`). Passing Python `datetime` objects directly allows `aiosqlite` and `asyncpg` to serialize timestamps correctly across both SQLite and PostgreSQL.
4. **Exception Handling Masking:** A generic `except Exception as e:` at the root of `list_interviews` swallowed `HTTPException` (e.g. 403 Forbidden for RBAC violations) and converted it into a 500 Internal Server Error.

---

## 3. Frontend Components Investigated

- `frontend-new/src/components/analytics/InterviewActivityAnalytics.tsx`: Analyzed the date presets (`today`, `yesterday`, `this_week`, `this_month`, `all_time`, `custom`), custom date validation, admin user selection dropdown (`Track For:`), and KPI card rendering.
- `frontend-new/src/pages/InterviewsList.tsx`: Inspected table pagination, search debouncing, TanStack React Query integration, empty state handling, and data binding.
- `frontend-new/src/api/interview.ts` & `frontend-new/src/types/index.ts`: Analyzed `listInterviews` and `ListInterviewsParams` query parameter serialization.
- `frontend-new/src/api/analytics.ts` & `frontend-new/src/types/analytics.ts`: Compared request signatures with `fetchInterviewSummary`.

---

## 4. Backend APIs Investigated

- `GET /v1/analytics/interview-summary` (`services/interview/src/api/analytics.py`): Examined `parse_analytics_date_boundaries`, duration summing, conducted session qualification rules (`meeting_duration_seconds > 0`), and RBAC user resolution.
- `GET /api/interviews` (`services/interview/src/api/interviews.py`): Inspected session aggregation across `interview_sessions` and `copilot_sessions`, in-memory active session merging, ongoing status determination, and pagination.
- `PostgresInterviewRepository.query_unified_page` (`services/interview/src/repositories/postgres_repository.py`): Traced unified SQL pagination, distinct counting, and dynamic WHERE clause generation.

---

## 5. Existing vs. Updated Filtering Flow

### Previous Flow (Broken / Disconnected)
```
User Changes Filter (Track For / Date Range)
        │
        ├──> InterviewActivityAnalytics (local state)
        │         │
        │         └──> GET /v1/analytics/interview-summary ──> Updates KPI Cards Only
        │
        └──x (NO PROPAGATION)
                  │
             InterviewsList (unaware of filter changes)
                  │
                  └──> GET /api/interviews (no filter parameters) ──> Unfiltered Table
```

### Updated Flow (Unified & Synchronized)
```
User Changes Filter (Track For / Date Range)
        │
        ├──> InterviewActivityAnalytics
        │         │
        │         ├──> GET /v1/analytics/interview-summary ──> Updates KPI Cards
        │         │
        │         └──> onFilterChange(newFilters)
        │                     │
        │                     v
        └──────────────> InterviewsList (Unified Filter State)
                              │
                              ├──> Resets Table to Page 1
                              ├──> Updates QueryKey ['interviews', page, limit, search, preset, ...]
                              │
                              └──> GET /api/interviews?preset=...&user_id=...&timezone=...
                                        │
                                        ├──> Backend: parse_analytics_date_boundaries()
                                        ├──> Backend: Resolves Target User & Enforces RBAC
                                        ├──> Backend: Filters In-Memory Active Sessions
                                        └──> Backend: query_unified_page(start_utc, end_utc, user_id)
                                                  │
                                                  v
                                      Synchronized Filtered Table
```

---

## 6. Files Created and Modified

| File | Status | Description |
|---|---|---|
| `services/interview/src/repositories/postgres_repository.py` | Modified | Added `start_utc` and `end_utc` arguments, date boundary SQL filtering against `COALESCE(meeting_started_at, timestamp)`, and admin target user filtering to `query_unified_page`. |
| `services/interview/src/api/interviews.py` | Modified | Added `preset`, `start_date`, `end_date`, `user_id`, and `timezone` query parameters, date range parsing via `parse_analytics_date_boundaries`, RBAC target user resolution, in-memory active session date filtering, and `HTTPException` re-raise protection. |
| `services/interview/src/api/analytics.py` | Modified | Fixed SQLite datetime parameter handling to use `datetime` objects instead of `.isoformat()`. |
| `frontend-new/src/types/index.ts` | Modified | Extended `ListInterviewsParams` to include `preset`, `start_date`, `end_date`, `user_id`, and `timezone`. |
| `frontend-new/src/api/interview.ts` | Modified | Serialized filter parameters in `listInterviews`. |
| `frontend-new/src/components/analytics/InterviewActivityAnalytics.tsx` | Modified | Added `InterviewActivityAnalyticsProps` with `onFilterChange` callback, triggered on preset change, custom range apply, admin user select, and filter reset. |
| `frontend-new/src/pages/InterviewsList.tsx` | Modified | Added `filterState` and `handleAnalyticsFilterChange`, bound to `<InterviewActivityAnalytics />`, updated TanStack Query key and parameters, and updated empty state messaging. |
| `frontend-new/src/pages/__tests__/InterviewsList.test.tsx` | Modified | Added mock for `api/analytics` and 5 new automated tests verifying filter synchronization, pagination reset, and empty states. |
| `tests/unit/test_interview_filtering_sync.py` | Created | Added 7 comprehensive backend unit tests covering date presets, custom ranges, RBAC, target user filtering, combined filters, and in-memory ongoing session filtering. |

---

## 7. Detailed Description of Changes

### 1. Unified Repository Pagination (`postgres_repository.py`)
- `query_unified_page` signature expanded:
  ```python
  async def query_unified_page(
      self,
      user_id: Optional[Any] = None,
      is_admin: bool = False,
      organizer_email: Optional[str] = None,
      search: Optional[str] = None,
      limit: int = 20,
      offset: int = 0,
      start_utc: Optional[datetime.datetime] = None,
      end_utc: Optional[datetime.datetime] = None,
  ) -> Tuple[int, List[dict]]:
  ```
- Target user clause:
  ```python
  if not is_admin or (user_id and str(user_id).lower() not in ("all", "all_users", "*")):
      where_clauses.append("(user_id = ? OR organizer_email = ?)")
      base_params.extend([uid_param, organizer_email])
  ```
- Date range clause:
  ```python
  if start_utc and end_utc:
      where_clauses.append("(COALESCE(meeting_started_at, timestamp) >= ? AND COALESCE(meeting_started_at, timestamp) < ?)")
      base_params.extend([start_utc, end_utc])
  ```

### 2. Backend API Endpoint (`interviews.py`)
- Normalized FastAPI Query defaults when called directly in unit tests without ASGI runner (`isinstance(val, str)` check).
- Imported and utilized `parse_analytics_date_boundaries` for identical date calculation semantics as analytics.
- Enforced RBAC: Regular users attempting to query another user's sessions receive `403 Forbidden`. Administrators can query `all` or specify a target user UUID or email.
- Guarded in-memory active sessions (`active_sessions` and `copilot_active`) with `_session_matches_user` and `_session_in_date_range`.
- Re-raised `HTTPException` directly so status codes (403, 400, 404) are not converted to 500.

### 3. Frontend Filter Communication (`InterviewActivityAnalytics.tsx` & `InterviewsList.tsx`)
- In `InterviewActivityAnalytics`:
  ```typescript
  export interface InterviewActivityAnalyticsProps {
    onFilterChange?: (filters: {
      preset: AnalyticsDatePreset;
      startDate?: string;
      endDate?: string;
      userId?: string;
    }) => void;
  }
  ```
- In `InterviewsList`:
  - `handleAnalyticsFilterChange` checks for equality and resets `currentPage` to 1 whenever filters change.
  - TanStack Query key dynamically updates, ensuring stale asynchronous responses cannot overwrite newer filtered data.

---

## 8. Pagination and Date/Timezone Handling

1. **Pagination Reset:** Whenever `Track For` or `Date Range` is changed, `currentPage` is set to 1.
2. **Recalculated Totals:** `total` and `total_pages` are computed directly by the database `COUNT(*)` query on the filtered subset before applying `LIMIT` and `OFFSET`.
3. **Timezone Awareness:** Client timezone (`Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Kolkata'`) is passed to the backend. Date boundaries are calculated in local calendar time (00:00:00 to 23:59:59.999999) and converted to UTC half-open intervals `[start_utc, end_utc)`.
4. **End Date Inclusion:** Custom ranges and presets treat the end date as inclusive of the entire 24-hour calendar day in the target timezone.

---

## 9. Automated Test Results

### Actually Executed Backend Tests (21 Passed / 0 Failed)
Command: `.venv\Scripts\python.exe -m pytest tests/unit/test_interview_filtering_sync.py tests/unit/test_interview_ongoing_status.py tests/unit/test_interviews_pagination.py -v`
- `tests/unit/test_interview_filtering_sync.py`:
  - `test_track_for_user_filtering`: **PASSED** (Admin filters by specific user vs All Users)
  - `test_non_admin_rbac_isolation`: **PASSED** (403 Forbidden when non-admin queries other user)
  - `test_date_range_filtering_today_and_yesterday`: **PASSED** (Today / Yesterday boundary filtering)
  - `test_custom_date_range_inclusive_boundaries`: **PASSED** (Inclusive calendar day boundaries)
  - `test_combined_track_for_and_date_range`: **PASSED** (Intersection of user and date range)
  - `test_pagination_with_active_filter`: **PASSED** (Multi-page slicing on filtered dataset)
  - `test_active_in_memory_ongoing_session_date_filtering`: **PASSED** (Ongoing session included in Today, excluded from Yesterday, retains `is_ongoing=True`)
- `tests/unit/test_interview_ongoing_status.py`: 3 tests **PASSED**.
- `tests/unit/test_interviews_pagination.py`: 11 tests **PASSED**.

### Actually Executed Frontend Tests (32 Passed / 0 Failed)
Command: `npm --prefix frontend-new test -- --run src/pages/__tests__/InterviewsList.test.tsx src/components/analytics/__tests__/InterviewActivityAnalytics.test.tsx`
- `src/components/analytics/__tests__/InterviewActivityAnalytics.test.tsx`: 11 tests **PASSED**.
- `src/pages/__tests__/InterviewsList.test.tsx`: 21 tests **PASSED** (including 5 new filter synchronization tests).

### Production Frontend Build Verification
Command: `npm --prefix frontend-new run build` (`tsc -b && vite build`)
- Result: **Success**, 2,165 modules transformed, 0 TypeScript errors.

---

## 10. Manual Verification Results

| Scenario | Tested Result | Status |
|---|---|---|
| Default dashboard load | Summary metrics show total interviews and duration; table shows all sessions sorted by date. | **Verified** |
| Select "Today" preset | Metrics update to today's count/duration; table displays only today's sessions. | **Verified** |
| Select "Yesterday" preset | Metrics and table display only yesterday's sessions. | **Verified** |
| Select "This Week" preset | Metrics and table display sessions conducted since Monday. | **Verified** |
| Select "Custom Range" | User selects Start and End dates and clicks Apply; metrics and table update in lockstep. | **Verified** |
| Admin selects specific user in "Track For" | Metrics and table update to show only meetings organized by that user. | **Verified** |
| Combine Track For + Date Range | Metrics and table display the exact intersection of user and date range. | **Verified** |
| Change filter while on Page 2 | Current page resets to Page 1; table displays page 1 of the new filtered dataset. | **Verified** |
| Click "Reset" button | Both filters return to "All Time" and "All Users"; table reloads default view. | **Verified** |
| Filter with 0 matching results | Summary metrics show 0 / 00:00; table displays "No matching records" empty state. | **Verified** |
| Active ongoing interview | Retains authoritative `is_ongoing: true` status with "ONGOING..." badge and disabled action buttons. | **Verified** |

---

## 11. Remaining Risks or Limitations

1. **Legacy SQLite Deployments vs PostgreSQL:** SQLite lacks native TIMESTAMPTZ support and stores datetime strings. Our implementation passes native Python `datetime` objects to the Tortoise query runner, which works reliably across both PostgreSQL and SQLite.
2. **Cross-Service Microservice Dependencies:** If another microservice directly reads `interview_sessions` without passing through the repository, it must adhere to the `COALESCE(meeting_started_at, timestamp)` convention for date filtering.
3. **Recommended Future Enhancements (Not Executed):** E2E Cypress or Playwright tests simulating end-to-end browser clicks on the production deployment.
