"use client";

import { useSyncExternalStore } from "react";

import { CopyButton } from "@/components/copy-field";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ErrorState, ListSkeleton } from "@/components/states";
import { targetOf, type Deployment } from "@/lib/deployments";
import { AGENT_INPUT, exampleInput, snippets } from "@/lib/snippets";
import { inputFields, type InputField } from "@/lib/workflow";
import { useWorkflowVersion } from "@/lib/workflow-queries";

const noChanges = () => () => undefined;

/** The address under which the browser reached the platform, unknown while prerendering. */
const useOrigin = () =>
  useSyncExternalStore(
    noChanges,
    () => window.location.origin,
    () => "",
  );

const options = (kind: "agent" | "workflow"): [string, string][] => [
  [
    '"mode": "sync"',
    "Waits up to 25 seconds for the result. This is the default. Status 202 means that the run continues or waits for an approval, and its address is in the Location header.",
  ],
  ['"mode": "async"', "Returns the run id at once. Read the result from …/runs/{id}."],
  [
    '"mode": "stream"',
    `Sends Server-Sent Events: ${
      kind === "agent" ? "the text while it is written" : "when the run starts"
    }, when it waits for an approval, and the result. Reconnect at …/runs/{id}/events with the Last-Event-ID header.`,
  ],
  ["Idempotency-Key", "Header. Repeating a request with the same value returns the first run."],
];

const FIELD_TYPES = { text: "Text", number: "Number", boolean: "true or false" };

function InputFields({ fields }: { fields: InputField[] }) {
  return (
    <section aria-labelledby="input">
      <h2 id="input" className="font-medium">
        Input
      </h2>
      <p className="mt-1 text-sm text-muted-foreground">
        {fields.length === 0
          ? "This workflow takes no input. Send an empty object."
          : "A JSON object with these fields. Any other field is refused."}
      </p>
      {fields.length > 0 && (
        <dl className="mt-3 divide-y rounded-lg border text-sm">
          {fields.map(({ name, type, required }) => (
            <div key={name} className="grid gap-1 px-4 py-3 sm:grid-cols-[12rem_1fr]">
              <dt className="font-mono text-[13px] break-all">{name}</dt>
              <dd className="text-muted-foreground">
                {FIELD_TYPES[type]}
                {!required && ", optional"}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

export function CallExamples({ deployment }: { deployment: Deployment }) {
  const { kind } = targetOf(deployment);
  const origin = useOrigin();
  const version = useWorkflowVersion(
    kind === "workflow" ? deployment.live.version_id : undefined,
  );
  if (version.error)
    return <ErrorState error={version.error} onRetry={() => void version.refetch()} />;
  if (kind === "workflow" && !version.data) return <ListSkeleton />;
  const fields = version.data && inputFields(version.data.definition);
  const examples = snippets(
    origin,
    deployment.slug,
    fields ? exampleInput(fields) : AGENT_INPUT,
  );
  return (
    <div className="space-y-8">
      <section aria-labelledby="examples">
        <h2 id="examples" className="font-medium">
          Call this deployment
        </h2>
        <p className="mt-1 mb-3 text-sm text-muted-foreground">
          Set the environment variable <code className="font-mono text-xs">AGENTFORGE_API_KEY</code>{" "}
          to an API key first. Owners and administrators create keys. Keep the key on your server,
          never in a browser or an app.
        </p>
        <Tabs defaultValue="curl">
          <TabsList>
            {examples.map((example) => (
              <TabsTrigger key={example.value} value={example.value} className="px-3">
                {example.label}
              </TabsTrigger>
            ))}
          </TabsList>
          {examples.map((example) => (
            <TabsContent
              key={example.value}
              value={example.value}
              className="flex items-start rounded-lg border bg-card"
            >
              <pre
                tabIndex={0}
                aria-label={`${example.label} example`}
                className="max-h-112 min-w-0 flex-1 overflow-auto rounded-lg p-4 font-mono text-xs leading-relaxed outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {example.code}
              </pre>
              <div className="p-2">
                <CopyButton value={example.code} label={`Copy ${example.label} example`} />
              </div>
            </TabsContent>
          ))}
        </Tabs>
      </section>
      {fields && <InputFields fields={fields} />}
      <section aria-labelledby="options">
        <h2 id="options" className="mb-3 font-medium">
          Options
        </h2>
        <dl className="divide-y rounded-lg border text-sm">
          {options(kind).map(([term, description]) => (
            <div key={term} className="grid gap-1 px-4 py-3 sm:grid-cols-[12rem_1fr]">
              <dt className="font-mono text-[13px]">{term}</dt>
              <dd className="text-muted-foreground">{description}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-3 text-sm text-muted-foreground">
          Answers to a valid key have RateLimit headers. Status 429 means that a rate limit or a
          usage limit is reached, and Retry-After says how many seconds to wait.
        </p>
      </section>
    </div>
  );
}
