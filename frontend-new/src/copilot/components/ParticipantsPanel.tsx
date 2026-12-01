import React, { useEffect, useState, useCallback } from 'react';
import { Users, UserPlus, UserMinus, RotateCcw, X, Shield, AlertCircle } from 'lucide-react';
import {
  listSessionParticipants,
  inviteSessionParticipant,
  revokeSessionParticipant,
  listUserDirectory,
} from '../../api/copilot';
import type { SessionParticipant, UserDirectoryEntry } from '../../types';
import { ConfirmDialog } from '../../components/ConfirmDialog';

interface ParticipantsPanelProps {
  sessionId: string;
  isOpen: boolean;
  canManage: boolean;
  onClose: () => void;
}

export const ParticipantsPanel: React.FC<ParticipantsPanelProps> = ({
  sessionId,
  isOpen,
  canManage,
  onClose,
}) => {
  const [participants, setParticipants] = useState<SessionParticipant[]>([]);
  const [directory, setDirectory] = useState<UserDirectoryEntry[]>([]);
  const [selectedUserId, setSelectedUserId] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [participantToRevoke, setParticipantToRevoke] = useState<SessionParticipant | null>(null);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    if (!sessionId || !isOpen) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const partRes = await listSessionParticipants(sessionId);
      setParticipants(partRes.participants || []);
      if (canManage) {
        const users = await listUserDirectory(sessionId);
        setDirectory(users || []);
      }
    } catch (err: any) {
      setErrorMsg(err?.response?.data?.detail || 'Failed to load participants.');
    } finally {
      setLoading(false);
    }
  }, [sessionId, isOpen, canManage]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  if (!isOpen) return null;

  const activeUserIds = new Set(
    participants
      .filter((p) => p.status === 'ACTIVE' && p.user_id)
      .map((p) => String(p.user_id))
  );
  const invitableUsers = directory.filter((u) => !activeUserIds.has(u.id));

  const handleInvite = async (userId: string) => {
    if (!userId || submitting || !canManage) return;
    setSubmitting(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      await inviteSessionParticipant(sessionId, userId);
      setSelectedUserId('');
      setSuccessMsg('Co-interviewer access granted.');
      await loadData();
    } catch (err: any) {
      setErrorMsg(err?.response?.data?.detail || 'Failed to invite co-interviewer.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleRevoke = (participant: SessionParticipant) => {
    if (!participant.id || submitting || !canManage) return;
    setRevokeError(null);
    setParticipantToRevoke(participant);
  };

  const handleConfirmRevoke = async () => {
    if (!participantToRevoke?.id || submitting || !canManage) return;
    const label = participantToRevoke.name || participantToRevoke.email || participantToRevoke.user_id;
    setSubmitting(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    setRevokeError(null);
    try {
      await revokeSessionParticipant(sessionId, participantToRevoke.id);
      setSuccessMsg(`Revoked access for ${label}.`);
      setParticipantToRevoke(null);
      await loadData();
    } catch (err: any) {
      const msg = err?.response?.data?.detail || 'Failed to revoke access.';
      setErrorMsg(msg);
      setRevokeError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="bg-white rounded-xl shadow-xl border border-border-gray w-full max-w-lg overflow-hidden">
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-border-gray bg-slate-50">
          <div className="flex items-center gap-2">
            <Users className="h-4 w-4 text-primary" />
            <h3 className="text-sm font-bold text-primary">Interview Participants</h3>
          </div>
          <button
            onClick={onClose}
            className="p-1 rounded-md text-muted-gray hover:text-primary hover:bg-slate-200/60 cursor-pointer"
            aria-label="Close participants panel"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-5 space-y-4 max-h-[75vh] overflow-y-auto">
          {errorMsg && (
            <div className="flex items-center gap-2 p-2.5 rounded-lg bg-red-50 border border-red-200 text-red-700 text-xs font-medium">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}
          {successMsg && (
            <div className="p-2.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-700 text-xs font-medium">
              {successMsg}
            </div>
          )}

          {canManage && (
            <div className="flex items-center gap-2">
              <select
                value={selectedUserId}
                onChange={(e) => setSelectedUserId(e.target.value)}
                disabled={submitting || loading}
                className="flex-1 text-xs border border-border-gray rounded-lg px-3 py-2 bg-white text-primary"
                aria-label="Select co-interviewer"
              >
                <option value="">Select a registered user to invite...</option>
                {invitableUsers.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.name ? `${u.name} (${u.email})` : u.email}
                    {u.role ? ` [${u.role}]` : ''}
                  </option>
                ))}
              </select>
              <button
                onClick={() => handleInvite(selectedUserId)}
                disabled={!selectedUserId || submitting}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-primary text-white text-xs font-bold disabled:opacity-50 cursor-pointer"
              >
                <UserPlus className="h-3.5 w-3.5" />
                Invite
              </button>
            </div>
          )}

          {loading ? (
            <p className="text-xs text-muted-gray py-4 text-center">Loading participants...</p>
          ) : participants.length === 0 ? (
            <p className="text-xs text-muted-gray py-4 text-center">No participants found.</p>
          ) : (
            <div className="divide-y divide-border-gray border border-border-gray rounded-lg">
              {participants.map((p, idx) => {
                const isOwner = p.role === 'OWNER';
                const isRevoked = p.status === 'REVOKED';
                return (
                  <div
                    key={p.id || `owner-${idx}`}
                    className="flex items-center justify-between px-3.5 py-2.5 text-xs"
                  >
                    <div className="min-w-0">
                      <div className="font-semibold text-primary truncate">
                        {p.name || p.email || p.user_id || 'Unknown User'}
                      </div>
                      {p.email && p.name && (
                        <div className="text-[11px] text-muted-gray truncate">{p.email}</div>
                      )}
                      <div className="flex items-center gap-1.5 mt-1">
                        <span
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-bold ${
                            isOwner
                              ? 'bg-purple-50 text-purple-700 border border-purple-200'
                              : 'bg-indigo-50 text-indigo-700 border border-indigo-200'
                          }`}
                        >
                          {isOwner && <Shield className="h-2.5 w-2.5" />}
                          {p.role}
                        </span>
                        {p.global_role && (
                          <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-slate-100 text-slate-700 border border-slate-200">
                            {p.global_role}
                          </span>
                        )}
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                            isRevoked
                              ? 'bg-red-50 text-red-700 border border-red-200'
                              : 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                          }`}
                        >
                          {p.status}
                        </span>
                      </div>
                    </div>

                    {canManage && !isOwner && p.id && (
                      <div className="shrink-0 ml-3">
                        {isRevoked ? (
                          p.user_id && (
                            <button
                              onClick={() => handleInvite(p.user_id!)}
                              disabled={submitting}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-slate-100 hover:bg-slate-200 text-primary font-semibold disabled:opacity-50 cursor-pointer"
                            >
                              <RotateCcw className="h-3 w-3" />
                              Re-invite
                            </button>
                          )
                        ) : (
                          <button
                            onClick={() => handleRevoke(p)}
                            disabled={submitting}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-red-50 hover:bg-red-100 text-red-700 border border-red-200 font-semibold disabled:opacity-50 cursor-pointer"
                          >
                            <UserMinus className="h-3 w-3" />
                            Revoke
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      <ConfirmDialog
        isOpen={Boolean(participantToRevoke)}
        testId="revoke-participant-confirm-dialog"
        title="Revoke Co-Interviewer Access?"
        message={
          <>
            Revoke access for{' '}
            <strong>
              {participantToRevoke?.name ||
                participantToRevoke?.email ||
                participantToRevoke?.user_id ||
                'the selected co-interviewer'}
            </strong>
            ?
          </>
        }
        confirmLabel="Revoke Access"
        cancelLabel="Cancel"
        variant="danger"
        theme="light"
        isLoading={submitting}
        error={revokeError}
        onConfirm={handleConfirmRevoke}
        onCancel={() => {
          if (!submitting) {
            setParticipantToRevoke(null);
            setRevokeError(null);
          }
        }}
      />
    </div>
  );
};
