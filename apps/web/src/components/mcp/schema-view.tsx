import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { schemaFields } from "@/lib/json-schema";

export function SchemaView({ schema }: { schema: Record<string, unknown> }) {
  const fields = schemaFields(schema);
  return (
    <div className="space-y-3">
      {fields.length === 0 ? (
        <p className="text-sm text-muted-foreground">This tool lists no parameters.</p>
      ) : (
        <div className="overflow-x-auto rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Parameter</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Description</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {fields.map((field) => (
                <TableRow key={field.name}>
                  <TableCell className="align-top">
                    <span className="font-mono text-[13px]">{field.name}</span>
                    <span className="block text-xs text-muted-foreground">
                      {field.required ? "Required" : "Optional"}
                    </span>
                  </TableCell>
                  <TableCell className="align-top text-muted-foreground">
                    {field.kind === "choice"
                      ? `one of ${field.choices.map((choice) => JSON.stringify(choice)).join(", ")}`
                      : field.type}
                  </TableCell>
                  <TableCell className="min-w-48 align-top whitespace-normal">
                    {field.description}
                    {field.rules.length > 0 && (
                      <span className="block text-xs text-muted-foreground">
                        {field.rules.join(", ")}
                      </span>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <details className="text-sm">
        <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">
          JSON Schema
        </summary>
        <pre
          tabIndex={0}
          className="mt-2 max-h-80 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs"
        >
          {JSON.stringify(schema, null, 2)}
        </pre>
      </details>
    </div>
  );
}
