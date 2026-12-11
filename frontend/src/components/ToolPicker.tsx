"use client";

import type { ReactNode } from "react";
import { useStoredValue } from "@/lib/stored";
import type { LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export type Tool = { key: string; label: string; hint?: string };

/** One row of buttons, one card shown at a time (frontend tidy-up, 11 Dec 2026). The choice is
 *  remembered in the browser under ``storageKey``; ``defaultKey`` is shown the first time ("" = none). */
export function ToolPicker({
  storageKey,
  tools,
  title,
  description,
  icon: Icon,
  defaultKey = "",
  render,
}: {
  storageKey: string;
  tools: Tool[];
  title: string;
  description?: string;
  icon?: LucideIcon;
  defaultKey?: string;
  render: (key: string) => ReactNode;
}) {
  const [stored, setTool] = useStoredValue(storageKey, defaultKey);
  const tool = stored === "" || tools.some((t) => t.key === stored) ? stored : defaultKey;

  return (
    <div className="space-y-3">
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center gap-2 text-base">
            {Icon && <Icon className="h-4 w-4" />} {title}
          </CardTitle>
          {description && <CardDescription>{description}</CardDescription>}
        </CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          {tools.map((t) => (
            <Button key={t.key} size="sm" variant={tool === t.key ? "default" : "outline"} title={t.hint}
                    onClick={() => setTool(tool === t.key ? "" : t.key)}>
              {t.label}
            </Button>
          ))}
        </CardContent>
      </Card>
      {tool && render(tool)}
    </div>
  );
}
