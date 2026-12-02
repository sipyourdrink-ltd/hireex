/* TanStack Query mutations for the four lifecycle endpoints + a
 *  one-shot session helper.
 *
 *  Each mutation invalidates the `agent.status` query on settle so the
 *  Overview/Controls UI reflects the new running/paused state without a
 *  page refresh. Optimistic toggles for `pause`/`resume` keep the
 *  Controls page snappy — `useMutation`'s `onMutate` patches the
 *  cached status in place and rollbacks on error. */
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";

import {
  pauseAgent,
  resumeAgent,
  startAgent,
  stopAgent,
} from "@/lib/agent/api";
import type {
  AgentMode,
  AgentStartResponse,
  AgentStatus,
  SessionRunBudget,
} from "@/lib/agent/types";
import { AGENT_STATUS_QUERY_KEY } from "@/hooks/agent/useAgentStatus";

interface PauseContext {
  prev?: AgentStatus;
}

export interface AgentMutations {
  start: ReturnType<typeof useStartAgentMutation>;
  stop: ReturnType<typeof useStopAgentMutation>;
  pause: ReturnType<typeof usePauseAgentMutation>;
  resume: ReturnType<typeof useResumeAgentMutation>;
  runSession: ReturnType<typeof useRunSessionMutation>;
}

function useStartAgentMutation() {
  const qc = useQueryClient();
  return useMutation<
    AgentStartResponse,
    Error,
    { mode?: AgentMode; budget?: SessionRunBudget }
  >({
    mutationFn: ({ mode, budget }) => startAgent(mode ?? "daemon", budget),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
    },
  });
}

function useStopAgentMutation() {
  const qc = useQueryClient();
  return useMutation<{ run_id?: string; stopped_at?: string }, Error, void>({
    mutationFn: stopAgent,
    onSettled: () => {
      qc.invalidateQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
    },
  });
}

function usePauseAgentMutation() {
  const qc = useQueryClient();
  return useMutation<{ status: string }, Error, void, PauseContext>({
    mutationFn: pauseAgent,
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
      const prev = qc.getQueryData<AgentStatus>(AGENT_STATUS_QUERY_KEY);
      if (prev) {
        qc.setQueryData<AgentStatus>(AGENT_STATUS_QUERY_KEY, {
          ...prev,
          paused: true,
        });
      }
      return { prev };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData(AGENT_STATUS_QUERY_KEY, ctx.prev);
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
    },
  });
}

function useResumeAgentMutation() {
  const qc = useQueryClient();
  return useMutation<{ status: string }, Error, void, PauseContext>({
    mutationFn: resumeAgent,
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
      const prev = qc.getQueryData<AgentStatus>(AGENT_STATUS_QUERY_KEY);
      if (prev) {
        qc.setQueryData<AgentStatus>(AGENT_STATUS_QUERY_KEY, {
          ...prev,
          paused: false,
        });
      }
      return { prev };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData(AGENT_STATUS_QUERY_KEY, ctx.prev);
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
    },
  });
}

function useRunSessionMutation() {
  const qc = useQueryClient();
  return useMutation<AgentStartResponse, Error, SessionRunBudget>({
    mutationFn: (budget) => startAgent("session", budget),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
    },
  });
}

export function useAgentMutations(): AgentMutations {
  return {
    start: useStartAgentMutation(),
    stop: useStopAgentMutation(),
    pause: usePauseAgentMutation(),
    resume: useResumeAgentMutation(),
    runSession: useRunSessionMutation(),
  };
}
