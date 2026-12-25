"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Archive, ArchiveRestore, Save } from "lucide-react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState, useSyncExternalStore } from "react";
import { toast } from "sonner";

import { FormDialog } from "@/components/form-dialog";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Editor, ProblemCount, UndoButtons, type Panel } from "@/components/workflows/editor";
import { LeaveGuard } from "@/components/workflows/leave-guard";
import { Outline } from "@/components/workflows/outline";
import { RunPanel } from "@/components/workflows/run-panel";
import { StudioContext, useStudio } from "@/components/workflows/studio-context";
import { WorkflowRuns } from "@/components/workflows/workflow-runs";
import { WorkflowVersions } from "@/components/workflows/workflow-versions";
import {
  api,
  errorMessage,
  type Workflow,
  type WorkflowDefinition,
  type WorkflowValidation,
  type WorkflowVersion,
} from "@/lib/api";
import { useSession } from "@/lib/session";
import { nodeStatuses, useWorkflowRun, useWorkflowVersion } from "@/lib/workflow-queries";
import { createStudio, isDirty, toDefinition } from "@/lib/workflow-store";

const WIDE = "(min-width: 1024px)";

function useIsWide() {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia(WIDE);
      query.addEventListener("change", notify);
      return () => query.removeEventListener("change", notify);
    },
    () => window.matchMedia(WIDE).matches,
    () => false,
  );
}

function SaveDialog({ workflow, onClose }: { workflow: Workflow; onClose: () => void }) {
  const queryClient = useQueryClient();
  const studio = useStudio((current) => current);
  const [note, setNote] = useState("");
  const save = useMutation({
    mutationFn: (definition: WorkflowDefinition) =>
      api.post<WorkflowVersion>(`/workflows/${workflow.id}/versions`, { definition, note }),
    onSuccess: (version, definition) => {
      studio.markSaved(definition);
      queryClient.setQueryData(["workflow-version", version.id], version);
      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
      toast.success(`Saved version ${version.number}`);
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={onClose}
      title={`Save version ${workflow.latest_version + 1}`}
      description="Earlier versions are kept, and runs that have started keep using theirs."
      submitLabel="Save version"
      pending={save.isPending}
      error={save.error}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate(toDefinition(studio));
      }}
    >
      <Field>
        <FieldLabel htmlFor="note">What changed (optional)</FieldLabel>
        <Input
          id="note"
          autoFocus
          maxLength={500}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
      </Field>
    </FormDialog>
  );
}

function Studio({ workflow, version }: { workflow: Workflow; version: WorkflowVersion }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { can } = useSession();
  const wide = useIsWide();
  const tab = useSearchParams().get("tab") ?? "editor";
  const [panel, setPanel] = useState<Panel>("settings");
  const [saving, setSaving] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const run = useWorkflowRun(runId).data;
  const load = useStudio((studio) => studio.load);
  const dirty = useStudio(isDirty);
  const archived = workflow.archived_at !== null;
  const editable = can("agents:write") && !archived;

  const draft = useStudio((studio) => JSON.stringify(toDefinition(studio)));
  const settled = useDebounced(draft, 400);
  const validation = useQuery({
    queryKey: ["workflow-validation", workflow.project_id, settled],
    queryFn: () =>
      api.post<WorkflowValidation>("/workflows/validate", {
        project_id: workflow.project_id,
        definition: JSON.parse(settled),
      }),
    enabled: editable,
    placeholderData: (previous) => previous,
  });
  const problems = validation.data?.problems ?? [];
  const checking = draft !== settled || validation.isFetching;

  const archive = useMutation({
    mutationFn: () => api.patch(`/workflows/${workflow.id}`, { archived: !archived }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["workflows"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const show = (value: string) =>
    router.replace(`/workflows/${workflow.id}?tab=${value}`, { scroll: false });

  const tabs = (
    <TabsList variant="line" className="justify-start">
      <TabsTrigger value="editor">{wide && editable ? "Editor" : "Steps"}</TabsTrigger>
      <TabsTrigger value="versions">Versions</TabsTrigger>
      <TabsTrigger value="runs">Runs</TabsTrigger>
    </TabsList>
  );
  const guard = <LeaveGuard active={dirty} />;

  if (tab === "editor" && wide && editable)
    return (
      <Tabs
        value={tab}
        onValueChange={show}
        // The canvas needs the whole window next to the navigation.
        className="fixed inset-y-0 right-0 left-60 z-10 gap-0 bg-background"
      >
        <header className="flex h-14 shrink-0 items-center gap-3 border-b px-4">
          <h1 className="min-w-0 truncate font-semibold">{workflow.name}</h1>
          <span className="font-mono text-xs text-muted-foreground">
            v{workflow.latest_version}
          </span>
          {tabs}
          <div className="ml-auto flex items-center gap-2">
            {validation.error ? (
              <span className="text-sm text-destructive">The workflow could not be checked.</span>
            ) : (
              <ProblemCount problems={problems.length} checking={checking} />
            )}
            <UndoButtons />
            <Button
              disabled={!dirty || checking}
              onClick={() => {
                if (problems.length === 0) return setSaving(true);
                setPanel("settings");
                toast.error("Fix the problems before you save.");
              }}
            >
              <Save aria-hidden /> Save version
            </Button>
          </div>
        </header>
        <Editor
          workflow={workflow}
          problems={problems}
          dirty={dirty}
          panel={panel}
          onPanelChange={setPanel}
          run={run}
          onStart={setRunId}
        />
        {saving && <SaveDialog workflow={workflow} onClose={() => setSaving(false)} />}
        {guard}
      </Tabs>
    );

  return (
    <>
      <PageHeader
        title={
          <>
            {workflow.name}{" "}
            <span className="font-mono text-sm font-normal text-muted-foreground">
              v{workflow.latest_version}
            </span>
          </>
        }
        description={workflow.description}
        actions={
          can("agents:write") && (
            <Button
              variant="outline"
              disabled={archive.isPending || dirty}
              onClick={() => archive.mutate()}
            >
              {archived ? <ArchiveRestore aria-hidden /> : <Archive aria-hidden />}
              {archived ? "Restore" : "Archive"}
            </Button>
          )
        }
      />
      {archived && (
        <p className="mb-6 rounded-md border px-4 py-3 text-sm text-muted-foreground">
          This workflow is archived. Restore it to edit or run it.
        </p>
      )}
      {dirty && (
        <p className="mb-6 rounded-md border border-warning/40 px-4 py-3 text-sm text-warning">
          The editor has changes that are not saved.
        </p>
      )}
      <Tabs value={tab} onValueChange={show}>
        <div className="mb-6 border-b">{tabs}</div>
        <TabsContent value="editor">
          <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
            <div className="min-w-0 space-y-3">
              {editable && (
                <p className="text-sm text-muted-foreground">
                  Open this page on a wider screen to edit the workflow.
                </p>
              )}
              <Outline definition={version.definition} statuses={nodeStatuses(run)} />
            </div>
            {!archived && (
              <section aria-label="Run" className="min-w-0 space-y-4">
                <RunPanel workflow={workflow} dirty={dirty} run={run} onStart={setRunId} />
              </section>
            )}
          </div>
        </TabsContent>
        <TabsContent value="versions">
          <WorkflowVersions
            workflowId={workflow.id}
            onEdit={
              editable
                ? (definition) => {
                    load(definition);
                    show("editor");
                  }
                : undefined
            }
          />
        </TabsContent>
        <TabsContent value="runs">
          <WorkflowRuns
            filter={`workflow_id=${workflow.id}`}
            empty={
              <EmptyState icon={Activity} title="No runs yet">
                Start one from the Run panel of the editor.
              </EmptyState>
            }
          />
        </TabsContent>
      </Tabs>
      {guard}
    </>
  );
}

function useDebounced<T>(value: T, delay: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return settled;
}

/** Holds the edits, so they survive a look at another tab. */
function StudioRoot({ workflow, version }: { workflow: Workflow; version: WorkflowVersion }) {
  const [store] = useState(() => createStudio(version.definition));
  return (
    <StudioContext value={store}>
      <Studio workflow={workflow} version={version} />
    </StudioContext>
  );
}

function WorkflowDetail() {
  const { id } = useParams<{ id: string }>();
  const workflow = useQuery({
    queryKey: ["workflows", id],
    queryFn: () => api.get<Workflow>(`/workflows/${id}`),
  });
  const version = useWorkflowVersion(workflow.data?.latest_version_id);
  const error = workflow.error ?? version.error;
  if (error) return <ErrorState error={error} onRetry={() => void workflow.refetch()} />;
  if (!workflow.data || !version.data) return <ListSkeleton />;
  return <StudioRoot key={id} workflow={workflow.data} version={version.data} />;
}

export default function WorkflowPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <WorkflowDetail />
    </Suspense>
  );
}
