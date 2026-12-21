"use client";

import * as React from "react";
import { Label, fieldClass } from "@/components/ui/input";
import type { IndexTarget } from "@/lib/api";

/**
 * Pick one or more IndexTargets inside a single region.
 *
 * The region dropdown restricts the choices so a selection can never span
 * regions or credentials; the parent derives credential/region from the
 * selected targets. Changing the region clears the current selection.
 */
export function IndexMultiPicker({
  indexes,
  region,
  onRegionChange,
  value,
  onChange,
  label = "Source (one or more indexes in the same region)",
  emptyHint = "No indexes defined for this region yet.",
}: {
  indexes: IndexTarget[];
  region: string;
  onRegionChange: (region: string) => void;
  value: number[];
  onChange: (ids: number[]) => void;
  label?: string;
  emptyHint?: string;
}) {
  const regions = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const idx of indexes) {
      if (!map.has(idx.region_code)) map.set(idx.region_code, idx.region_code);
    }
    return [...map.keys()].sort();
  }, [indexes]);

  const options = React.useMemo(
    () =>
      indexes
        .filter((idx) => idx.region_code === region)
        .sort((a, b) => a.name.localeCompare(b.name)),
    [indexes, region]
  );

  function toggle(id: number) {
    onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id]);
  }

  return (
    <div className="space-y-2">
      <Label>{label}</Label>
      <select
        className={fieldClass}
        value={region}
        onChange={(e) => {
          onRegionChange(e.target.value);
          onChange([]);
        }}
      >
        <option value="">Select a region…</option>
        {regions.map((code) => (
          <option key={code} value={code}>
            {code}
          </option>
        ))}
      </select>
      {region ? (
        options.length === 0 ? (
          <p className="text-xs text-muted-foreground">{emptyHint}</p>
        ) : (
          <div className="max-h-52 divide-y divide-border/50 overflow-y-auto border border-border/70 bg-background">
            {options.map((idx) => (
              <label
                key={idx.id}
                className="flex cursor-pointer items-start gap-2.5 px-3 py-2 text-sm transition-colors hover:bg-accent/40"
              >
                <input
                  type="checkbox"
                  className="mt-0.5 h-4 w-4"
                  checked={value.includes(idx.id)}
                  onChange={() => toggle(idx.id)}
                  aria-label={`Use index ${idx.name}`}
                />
                <span className="min-w-0 flex-1">
                  <span className="font-medium">{idx.name}</span>
                  <span className="ml-1.5 font-mono text-[11px] text-muted-foreground">
                    {idx.physical_index
                      ? `index ${idx.physical_index}`
                      : idx.full_index_string
                        ? "index"
                        : "Default (org default)"}
                  </span>
                  {idx.credential_label ? (
                    <span className="block font-mono text-[11px] text-muted-foreground">
                      credential {idx.credential_label}
                    </span>
                  ) : null}
                </span>
              </label>
            ))}
          </div>
        )
      ) : null}
      <p className="text-[11px] text-muted-foreground">
        {value.length === 0
          ? "Pick one or more indexes in the same region."
          : `${value.length} index${value.length === 1 ? "" : "es"} selected — each is queried and rows are combined.`}
      </p>
    </div>
  );
}
