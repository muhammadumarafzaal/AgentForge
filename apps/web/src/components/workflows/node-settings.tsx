"use client";

import { useQuery } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { useModelSupport } from "@/components/agents/config-fields";
import { FieldDescription } from "@/components/ui/field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import {
  ChoiceSetting,
  NumberSetting,
  ReferenceSetting,
  TextSetting,
} from "@/components/workflows/settings-fields";
import { useStudio } from "@/components/workflows/studio-context";
import { modelOptions, parseRef, refKey } from "@/lib/agent-form";
import { api, type Agent, type AgentVersion, type Page } from "@/lib/api";
import { RETRIEVAL_MODES, useKnowledgeBases } from "@/lib/knowledge";
import { mcpToolQuery, useProjectTools } from "@/lib/mcp";
import { useModels, useProviders, useTools } from "@/lib/queries";
import {
  emptyRoute,
  emptyRule,
  type NodeOf,
  type NodeType,
  type WorkflowNode,
} from "@/lib/workflow";

type Props<T extends NodeType> = { node: NodeOf<T> };
type Rules = NodeOf<"condition">["config"];

/** Stores a changed configuration. `step` groups the keystrokes in one field for undo. */
function useSave<T extends NodeType>(node: NodeOf<T>) {
  const updateNode = useStudio((studio) => studio.updateNode);
  return (config: Partial<NodeOf<T>["config"]>, step: string) =>
    updateNode({ ...node, config: { ...node.config, ...config } } as WorkflowNode, step);
}

const replace = <T,>(items: T[], index: number, item: T) =>
  items.map((current, i) => (i === index ? item : current));
const without = <T,>(items: T[], index: number) => items.filter((_, i) => i !== index);

function RemoveButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button type="button" variant="ghost" size="icon-sm" aria-label={label} onClick={onClick}>
      <Trash2 />
    </Button>
  );
}

function AddButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button type="button" variant="outline" size="sm" className="self-start" onClick={onClick}>
      <Plus aria-hidden /> {label}
    </Button>
  );
}

const box = "space-y-3 rounded-lg border p-3";

const INPUT_TYPES = [
  { value: "text", label: "Text" },
  { value: "number", label: "Number" },
  { value: "boolean", label: "Yes or no" },
];

function StartSettings({ node }: Props<"start">) {
  const save = useSave(node);
  const { inputs } = node.config;
  return (
    <>
      <p className="text-sm text-muted-foreground">
        A run asks for these values. Later steps read them as input.name.
      </p>
      {inputs.map((input, index) => {
        const update = (change: Partial<typeof input>) =>
          save({ inputs: replace(inputs, index, { ...input, ...change }) }, `input-${index}`);
        return (
          <div key={index} role="group" aria-label={`Input ${index + 1}`} className={box}>
            <div className="flex items-end gap-2">
              <TextSetting
                label="Name"
                field={`config.inputs.${index}.name`}
                value={input.name}
                onChange={(name) => update({ name })}
              />
              <RemoveButton
                label={`Remove input ${input.name || index + 1}`}
                onClick={() => save({ inputs: without(inputs, index) }, `input-remove-${index}`)}
              />
            </div>
            <ChoiceSetting
              label="Type"
              field={`config.inputs.${index}.type`}
              value={input.type}
              onChange={(type) => update({ type: type as typeof input.type })}
              options={INPUT_TYPES}
            />
            <Label>
              <Checkbox
                checked={input.required}
                onCheckedChange={(required) => update({ required })}
              />
              Required
            </Label>
          </div>
        );
      })}
      <AddButton
        label="Add input"
        onClick={() =>
          save(
            { inputs: [...inputs, { name: "", type: "text", required: true }] },
            `input-add-${inputs.length}`,
          )
        }
      />
    </>
  );
}

function EndSettings({ node }: Props<"end">) {
  const save = useSave(node);
  return (
    <TextSetting
      label="Output"
      field="config.output"
      description="What the run returns. A single value keeps its type."
      template
      multiline
      value={node.config.output}
      onChange={(output) => save({ output }, "output")}
    />
  );
}

function AgentSettings({ node, projectId }: Props<"agent"> & { projectId: string }) {
  const save = useSave(node);
  const versionId = node.config.agent_version_id;
  const [picked, setPicked] = useState<string | null>(null);
  const agents = useQuery({
    queryKey: ["agents", "list", "project", projectId],
    queryFn: () => api.get<Page<Agent>>(`/agents?limit=100&project_id=${projectId}`),
  });
  const current = useQuery({
    queryKey: ["agent-version", versionId],
    queryFn: () => api.get<AgentVersion>(`/agent-versions/${versionId}`),
    enabled: Boolean(versionId),
    staleTime: Infinity,
  });
  // The picked one shows until its version has loaded.
  const agentId = current.data?.agent_id ?? picked;
  const versions = useQuery({
    queryKey: ["agents", agentId, "versions"],
    queryFn: () => api.get<Page<AgentVersion>>(`/agents/${agentId}/versions?limit=100`),
    enabled: Boolean(agentId),
  });
  return (
    <>
      <ChoiceSetting
        label="Agent"
        field="config.agent_version_id"
        value={agentId}
        onChange={(id) => {
          setPicked(id);
          const agent = agents.data?.items.find((item) => item.id === id);
          if (agent) save({ agent_version_id: agent.latest_version_id }, "agent");
        }}
        options={(agents.data?.items ?? []).map((a) => ({ value: a.id, label: a.name }))}
        placeholder="Choose an agent"
        description="Only agents of this project can be used."
      />
      {agents.data?.items.length === 0 && (
        <FieldDescription>
          This project has no agents. <Link href={`/agents/new?project=${projectId}`}>Create one</Link>{" "}
          first.
        </FieldDescription>
      )}
      {versions.data && (
        <ChoiceSetting
          label="Version"
          field="version"
          value={versionId}
          onChange={(id) => save({ agent_version_id: id }, "agent-version")}
          options={versions.data.items.map((version, index) => ({
            value: version.id,
            label: `Version ${version.number}${index === 0 ? " (latest)" : ""}`,
          }))}
          description="Later versions of the agent do not change this workflow."
        />
      )}
      <TextSetting
        label="Message"
        field="config.input"
        template
        multiline
        value={node.config.input}
        onChange={(input) => save({ input }, "input")}
      />
    </>
  );
}

const EFFORT = ["default", "low", "medium", "high", "xhigh", "max"];

function ModelSettings({ node }: Props<"llm">) {
  const save = useSave(node);
  const { model } = node.config;
  const models = useModels();
  const providers = useProviders();
  const primary = model.primary.model ? refKey(model.primary) : "";
  const supports = useModelSupport(primary);
  const names = new Map(providers.data?.filter((p) => p.enabled).map((p) => [p.id, p.name]));
  const options = modelOptions(models.data?.filter((m) => names.has(m.provider_id)) ?? [], names);
  const update = (change: Partial<typeof model>, step: string) =>
    save({ model: { ...model, ...change } }, step);
  return (
    <>
      <ChoiceSetting
        label="Model"
        field="config.model"
        value={primary || null}
        // The next model may not accept these settings.
        onChange={(key) =>
          update({ primary: parseRef(key), temperature: null, effort: null }, "model")
        }
        options={options}
        placeholder="Choose a model"
      />
      {models.isSuccess && providers.isSuccess && options.length === 0 && (
        <FieldDescription>
          No models are available. <Link href="/integrations">Connect a provider</Link> first.
        </FieldDescription>
      )}
      <TextSetting
        label="System prompt (optional)"
        field="config.system_prompt"
        template
        multiline
        value={node.config.system_prompt}
        onChange={(system_prompt) => save({ system_prompt }, "system-prompt")}
      />
      <TextSetting
        label="Prompt"
        field="config.prompt"
        template
        multiline
        value={node.config.prompt}
        onChange={(prompt) => save({ prompt }, "prompt")}
      />
      <NumberSetting
        label="Maximum output tokens"
        field="config.model.max_output_tokens"
        min={1}
        max={128_000}
        value={model.max_output_tokens}
        onChange={(max_output_tokens) => update({ max_output_tokens }, "max-tokens")}
      />
      {supports.effort && (
        <ChoiceSetting
          label="Effort"
          field="config.model.effort"
          value={model.effort ?? "default"}
          onChange={(effort) =>
            update({ effort: effort === "default" ? null : (effort as typeof model.effort) }, "effort")
          }
          options={EFFORT.map((value) => ({ value, label: value }))}
        />
      )}
    </>
  );
}

type Schema = { type?: string; description?: string };

/** Arguments are text with placeholders. Other types are read once the field is left. */
function readArgument(text: string, { type }: Schema): unknown {
  if (type === "string" || text.includes("{{")) return text;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function ArgumentSettings({
  schema,
  values,
  onChange,
}: {
  schema: Record<string, unknown> | undefined;
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>, step: string) => void;
}) {
  const properties = (schema?.properties ?? {}) as Record<string, Schema>;
  const required = (schema?.required ?? []) as string[];
  const setArgument = (name: string, value: unknown) => {
    const next = { ...values, [name]: value };
    if (value === "" && !required.includes(name)) delete next[name];
    onChange(next, `argument-${name}`);
  };
  return Object.entries(properties).map(([name, property]) => {
    const value = values[name] ?? "";
    const text = typeof value === "string" ? value : JSON.stringify(value);
    return (
      <TextSetting
        key={name}
        label={required.includes(name) ? name : `${name} (optional)`}
        field={`config.arguments.${name}`}
        description={property.description}
        template
        value={text}
        onChange={(next) => setArgument(name, next)}
        onBlur={() => {
          const parsed = readArgument(text, property);
          if (text && parsed !== text && typeof value === "string") setArgument(name, parsed);
        }}
      />
    );
  });
}

function ToolSettings({ node }: Props<"tool">) {
  const save = useSave(node);
  const tools = useTools();
  const tool = tools.data?.find((item) => item.name === node.config.tool);
  return (
    <>
      <ChoiceSetting
        label="Tool"
        field="config.tool"
        value={node.config.tool || null}
        onChange={(name) => save({ tool: name, arguments: {} }, "tool")}
        options={(tools.data ?? []).map((t) => ({ value: t.name, label: t.name }))}
        placeholder="Choose a tool"
        description={tool?.description}
      />
      <ArgumentSettings
        schema={tool?.parameters}
        values={node.config.arguments}
        onChange={(values, step) =>
          save({ arguments: values as typeof node.config.arguments }, step)
        }
      />
    </>
  );
}

function McpToolSettings({ node, projectId }: Props<"mcp_tool"> & { projectId: string }) {
  const save = useSave(node);
  const toolId = node.config.tool_id;
  const usable = useProjectTools(projectId);
  const tools = usable.data?.items ?? [];
  const tool = useQuery({ ...mcpToolQuery(toolId), enabled: Boolean(toolId), retry: false });
  const options = tools.map((t) => ({ value: t.id, label: t.model_name }));
  if (toolId && usable.isSuccess && !tools.some((t) => t.id === toolId))
    options.push({ value: toolId, label: `${tool.data?.model_name ?? "Removed tool"} (unavailable)` });
  return (
    <>
      <ChoiceSetting
        label="MCP tool"
        field="config.tool_id"
        value={toolId || null}
        onChange={(tool_id) => save({ tool_id, arguments: {} }, "tool")}
        options={options}
        placeholder="Choose a tool"
        description={tool.data?.description}
      />
      {usable.isSuccess && options.length === 0 && (
        <FieldDescription>
          No MCP tools are enabled for this project. Review them in the{" "}
          <Link href="/mcp">MCP Registry</Link>.
        </FieldDescription>
      )}
      {tool.data?.policy === "require_approval" && (
        <FieldDescription>
          The run waits here until an owner or admin approves the exact call.
        </FieldDescription>
      )}
      <ArgumentSettings
        schema={tool.data?.input_schema}
        values={node.config.arguments}
        onChange={(values, step) =>
          save({ arguments: values as typeof node.config.arguments }, step)
        }
      />
    </>
  );
}

function RetrieverSettings({ node, projectId }: Props<"retriever"> & { projectId: string }) {
  const save = useSave(node);
  const bases = useKnowledgeBases(projectId);
  const { retrieval } = node.config;
  const update = (change: Partial<typeof retrieval>, step: string) =>
    save({ retrieval: { ...retrieval, ...change } }, step);
  return (
    <>
      <ChoiceSetting
        label="Knowledge base"
        field="config.knowledge_base_id"
        value={node.config.knowledge_base_id || null}
        onChange={(knowledge_base_id) => save({ knowledge_base_id }, "knowledge-base")}
        options={(bases.data?.items ?? []).map((base) => ({ value: base.id, label: base.name }))}
        placeholder="Choose a knowledge base"
        description="Finds only documents that the person running the workflow may read."
      />
      {bases.data?.items.length === 0 && (
        <FieldDescription>
          This project has no knowledge bases. Create one in the{" "}
          <Link href="/knowledge">Knowledge Hub</Link>.
        </FieldDescription>
      )}
      <TextSetting
        label="Question"
        field="config.query"
        template
        multiline
        value={node.config.query}
        onChange={(query) => save({ query }, "query")}
      />
      <ChoiceSetting
        label="Search by"
        field="config.retrieval.mode"
        value={retrieval.mode}
        onChange={(mode) => update({ mode: mode as typeof retrieval.mode }, "mode")}
        options={RETRIEVAL_MODES}
      />
      <NumberSetting
        label="Passages"
        field="config.retrieval.top_k"
        min={1}
        max={20}
        value={retrieval.top_k}
        onChange={(top_k) => update({ top_k }, "top-k")}
      />
    </>
  );
}

const OPERATORS = [
  { value: "equals", label: "equals" },
  { value: "not_equals", label: "does not equal" },
  { value: "contains", label: "contains" },
  { value: "not_contains", label: "does not contain" },
  { value: "starts_with", label: "starts with" },
  { value: "greater_than", label: "is greater than" },
  { value: "less_than", label: "is less than" },
  { value: "at_least", label: "is at least" },
  { value: "at_most", label: "is at most" },
  { value: "is_empty", label: "is empty" },
  { value: "is_not_empty", label: "is not empty" },
  { value: "is_true", label: "is true" },
  { value: "is_false", label: "is false" },
];
const UNARY = ["is_empty", "is_not_empty", "is_true", "is_false"];

function RulesEditor({
  value,
  field,
  onChange,
}: {
  value: Rules;
  field: string;
  onChange: (rules: Rules, step: string) => void;
}) {
  const { rules } = value;
  return (
    <>
      {rules.map((rule, index) => {
        const update = (change: Partial<typeof rule>) =>
          onChange(
            { ...value, rules: replace(rules, index, { ...rule, ...change }) },
            `rule-${index}`,
          );
        return (
          <div key={index} role="group" aria-label={`Rule ${index + 1}`} className={box}>
            <ReferenceSetting
              label="Value"
              field={`${field}.rules.${index}.left`}
              value={rule.left}
              onChange={(left) => update({ left })}
            />
            <ChoiceSetting
              label="Comparison"
              field={`${field}.rules.${index}.operator`}
              value={rule.operator}
              onChange={(operator) => update({ operator: operator as typeof rule.operator })}
              options={OPERATORS}
            />
            {!UNARY.includes(rule.operator) && (
              <TextSetting
                label="Compare with"
                field={`${field}.rules.${index}.right`}
                template
                value={rule.right}
                onChange={(right) => update({ right })}
              />
            )}
            {rules.length > 1 && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() =>
                  onChange({ ...value, rules: without(rules, index) }, `rule-remove-${index}`)
                }
              >
                <Trash2 aria-hidden /> Remove rule
              </Button>
            )}
          </div>
        );
      })}
      {rules.length > 1 && (
        <ChoiceSetting
          label="Combine"
          field={`${field}.match`}
          value={value.match}
          onChange={(match) => onChange({ ...value, match: match as Rules["match"] }, "match")}
          options={[
            { value: "all", label: "All rules have to match" },
            { value: "any", label: "One matching rule is enough" },
          ]}
        />
      )}
      <AddButton
        label="Add rule"
        onClick={() =>
          onChange({ ...value, rules: [...rules, emptyRule()] }, `rule-add-${rules.length}`)
        }
      />
    </>
  );
}

function RouterSettings({ node }: Props<"router">) {
  const save = useSave(node);
  const renameBranch = useStudio((studio) => studio.renameBranch);
  const { routes } = node.config;
  return (
    <>
      <p className="text-sm text-muted-foreground">
        The first route that matches is taken. If none does, the run follows Otherwise.
      </p>
      {routes.map((route, index) => {
        const update = (change: Partial<typeof route>, step: string) =>
          save({ routes: replace(routes, index, { ...route, ...change }) }, `${step}-${index}`);
        return (
          <fieldset key={index} className="space-y-3 border-t pt-4">
            <legend className="sr-only">Route {index + 1}</legend>
            <div className="flex items-end gap-2">
              <TextSetting
                label="Route name"
                field={`config.routes.${index}.key`}
                value={route.key}
                onChange={(key) => {
                  update({ key }, "route-key");
                  renameBranch(node.id, route.key, key);
                }}
              />
              {routes.length > 1 && (
                <RemoveButton
                  label={`Remove route ${route.key || index + 1}`}
                  onClick={() => {
                    save({ routes: without(routes, index) }, `route-remove-${index}`);
                    renameBranch(node.id, route.key, null);
                  }}
                />
              )}
            </div>
            <RulesEditor
              value={route.when}
              field={`config.routes.${index}.when`}
              onChange={(when, step) => update({ when }, `route-${step}`)}
            />
          </fieldset>
        );
      })}
      <AddButton
        label="Add route"
        onClick={() =>
          save(
            { routes: [...routes, emptyRoute(routes.map((r) => r.key))] },
            `route-add-${routes.length}`,
          )
        }
      />
    </>
  );
}

const OPERATIONS = [
  { value: "keep", label: "Keep as it is" },
  { value: "trim", label: "Remove surrounding spaces" },
  { value: "lowercase", label: "Lowercase" },
  { value: "uppercase", label: "Uppercase" },
  { value: "to_number", label: "Convert to a number" },
  { value: "parse_json", label: "Read as JSON" },
  { value: "length", label: "Length" },
];

function TransformSettings({ node }: Props<"transform">) {
  const save = useSave(node);
  const { fields } = node.config;
  return (
    <>
      {fields.map((item, index) => {
        const update = (change: Partial<typeof item>) =>
          save({ fields: replace(fields, index, { ...item, ...change }) }, `field-${index}`);
        return (
          <div key={index} role="group" aria-label={`Field ${index + 1}`} className={box}>
            <div className="flex items-end gap-2">
              <TextSetting
                label="Name"
                field={`config.fields.${index}.name`}
                value={item.name}
                onChange={(name) => update({ name })}
              />
              {fields.length > 1 && (
                <RemoveButton
                  label={`Remove field ${item.name || index + 1}`}
                  onClick={() => save({ fields: without(fields, index) }, `field-remove-${index}`)}
                />
              )}
            </div>
            <TextSetting
              label="Value"
              field={`config.fields.${index}.value`}
              template
              multiline
              value={item.value}
              onChange={(value) => update({ value })}
            />
            <ChoiceSetting
              label="Conversion"
              field={`config.fields.${index}.operation`}
              value={item.operation}
              onChange={(operation) => update({ operation: operation as typeof item.operation })}
              options={OPERATIONS}
            />
          </div>
        );
      })}
      <AddButton
        label="Add field"
        onClick={() =>
          save(
            { fields: [...fields, { name: "", value: "", operation: "keep" }] },
            `field-add-${fields.length}`,
          )
        }
      />
    </>
  );
}

function ApprovalSettings({ node }: Props<"human_approval">) {
  const save = useSave(node);
  return (
    <>
      <p className="text-sm text-muted-foreground">
        The run stops here until an owner or admin decides. When Approved leads straight to a tool
        or an agent, they see exactly what it will do, and nothing else can run in its place.
      </p>
      <TextSetting
        label="Question"
        field="config.title"
        template
        value={node.config.title}
        onChange={(title) => save({ title }, "title")}
      />
      <TextSetting
        label="Details (optional)"
        field="config.message"
        template
        multiline
        value={node.config.message}
        onChange={(message) => save({ message }, "message")}
      />
      <NumberSetting
        label="Expires after (hours)"
        field="config.expires_hours"
        description="Without a decision by then, the request counts as rejected."
        min={1}
        max={168}
        value={node.config.expires_hours}
        onChange={(expires_hours) => save({ expires_hours }, "expiry")}
      />
    </>
  );
}

function Note({ children }: { children: string }) {
  return <p className="text-sm text-muted-foreground">{children}</p>;
}

export function NodeSettings({ node, projectId }: { node: WorkflowNode; projectId: string }) {
  const updateNode = useStudio((studio) => studio.updateNode);
  switch (node.type) {
    case "start":
      return <StartSettings node={node} />;
    case "end":
      return <EndSettings node={node} />;
    case "agent":
      return <AgentSettings node={node} projectId={projectId} />;
    case "llm":
      return <ModelSettings node={node} />;
    case "tool":
      return <ToolSettings node={node} />;
    case "human_approval":
      return <ApprovalSettings node={node} />;
    case "condition":
      return (
        <RulesEditor
          value={node.config}
          field="config"
          onChange={(config, step) => updateNode({ ...node, config }, step)}
        />
      );
    case "router":
      return <RouterSettings node={node} />;
    case "transform":
      return <TransformSettings node={node} />;
    case "parallel":
      return <Note>Connect this step to every path that should start. They run at the same time.</Note>;
    case "join":
      return <Note>The run continues here once every path of the parallel step has arrived.</Note>;
    case "mcp_tool":
      return <McpToolSettings node={node} projectId={projectId} />;
    case "retriever":
      return <RetrieverSettings node={node} projectId={projectId} />;
  }
}
