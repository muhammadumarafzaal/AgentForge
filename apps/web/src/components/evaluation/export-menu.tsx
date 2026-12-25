"use client";

import { useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { errorMessage } from "@/lib/api";
import { download } from "@/lib/download";
import type { FileFormat } from "@/lib/evaluation";

const LABEL: Record<FileFormat, string> = { csv: "CSV", json: "JSON", jsonl: "JSON lines" };

export function ExportMenu({ path, fileName }: { path: string; fileName: string }) {
  const save = useMutation({
    mutationFn: (format: FileFormat) =>
      download(`${path}?format=${format}`, `${fileName}.${format}`),
    onError: (error) => toast.error(errorMessage(error)),
  });
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="outline" disabled={save.isPending} />}>
        <Download aria-hidden /> Export
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {(["csv", "json", "jsonl"] as const).map((format) => (
          <DropdownMenuItem key={format} onClick={() => save.mutate(format)}>
            {LABEL[format]}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
