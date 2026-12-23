"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  ChevronsUpDown,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { GroupStatus, GroupSummary, listGroups, retryGroup } from "@/lib/api";
import { formatEpoch } from "@/lib/time";

const STATUS: Record<
  GroupStatus,
  { label: string; tone: "neutral" | "success" | "warning" | "danger" | "info" }
> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Running", tone: "info" },
  completed: { label: "Completed", tone: "success" },
  partial: { label: "Partial", tone: "warning" },
  failed: { label: "Failed", tone: "danger" },
  canceled: { label: "Canceled", tone: "neutral" },
};

const STATUS_ORDER: Record<GroupStatus, number> = {
  running: 0,
  queued: 1,
  failed: 2,
  partial: 3,
  canceled: 4,
  completed: 5,
};

const num = (n: number) => n.toLocaleString("en-US");

function pctOf(group: GroupSummary): number {
  const done = group.completed + group.failed + group.canceled;
  return group.total_jobs ? Math.round((done / group.total_jobs) * 100) : 0;
}

function barClass(group: GroupSummary): string {
  if (group.status === "failed") return "bg-danger";
  if (group.status === "partial") return "bg-warning";
  if (group.status === "completed") return "bg-success";
  if (group.status === "running") return "bg-primary";
  return "bg-muted-foreground";
}

function countsLine(group: GroupSummary): string {
  const parts: string[] = [];
  if (group.completed || (group.running > 0 && group.completed === 0)) {
    parts.push(`${group.completed} compl`);
  }
  if (group.failed) parts.push(`${group.failed} fail`);
  if (group.canceled) parts.push(`${group.canceled} canceled`);
  if (group.running) parts.push(`${group.running} running`);
  if (group.queued) parts.push(`${group.queued} queued`);
  return parts.join(", ") || "0 compl";
}

function formatCreated(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.toLocaleString("en-GB", {
    timeZone: "UTC",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  })} UTC`.replace(",", "");
}

type SortKey = "name" | "status" | "window" | "owner" | "progress" | "rows";

function groupSubline(group: GroupSummary): string {
  // Auto-named groups already say "N searches" in the title; show when they
  // were created instead of repeating the count.
  if (group.name.trim().toLowerCase().startsWith("group")) {
    return formatCreated(group.created_at);
  }
  return `${group.total_jobs} search${group.total_jobs === 1 ? "" : "es"}`;
}

export default function GroupsPage() {
  const qc = useQueryClient();
  const router = useRouter();
  const groups = useQuery({
    queryKey: ["groups"],
    queryFn: () => listGroups(100),
    refetchInterval: 5_000,
  });
  const [sort, setSort] = React.useState<{ key: SortKey; dir: "asc" | "desc" } | null>(null);

  const retry = useMutation({
    mutationFn: (id: number) => retryGroup(id),
    onSuccess: (created) => {
      qc.invalidateQueries({ queryKey: ["groups"] });
      router.push(`/groups/${created.id}`);
    },
  });

  function toggleSort(key: SortKey) {
    setSort((current) =>
      current?.key === key
        ? { key, dir: current.dir === "asc" ? "desc" : "asc" }
        : { key, dir: "asc" }
    );
  }

  const sorted = React.useMemo(() => {
    const rows = [...(groups.data ?? [])];
    if (!sort) return rows;
    const sign = sort.dir === "asc" ? 1 : -1;
    const compare = (a: GroupSummary, b: GroupSummary): number => {
      switch (sort.key) {
        case "name":
          return a.name.localeCompare(b.name);
        case "status":
          return STATUS_ORDER[a.status] - STATUS_ORDER[b.status];
        case "window":
          return a.start_epoch - b.start_epoch;
        case "owner":
          return (a.created_by ?? "").localeCompare(b.created_by ?? "");
        case "progress":
          return pctOf(a) - pctOf(b);
        case "rows":
          return a.rows_written - b.rows_written;
      }
    };
    return rows.sort((a, b) => compare(a, b) * sign);
  }, [groups.data, sort]);

  function SortHeader({ label, sortKey }: { label: string; sortKey: SortKey }) {
    const active = sort?.key === sortKey;
    return (
      <button
        type="button"
        className="inline-flex items-center gap-1 text-left font-medium uppercase tracking-wider hover:text-foreground"
        onClick={() => toggleSort(sortKey)}
      >
        {label}
        <ChevronsUpDown
          className={`h-3 w-3 ${active ? "text-foreground" : "text-muted-foreground/60"}`}
        />
      </button>
    );
  }

  return (
    <div className="mx-auto max-w-[1500px] animate-fade-in px-4 py-4">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[10px] uppercase tracking-wider text-muted-foreground">Extract</p>
          <h1 className="text-base font-semibold tracking-tight">Group extractions</h1>
          <p className="text-xs text-muted-foreground">
            One shared time window, one job per saved search. Each search keeps its own index,
            filter and file; the group tracks them together.
          </p>
        </div>
        <Link href="/groups/new">
          <Button size="sm">
            <Plus className="h-3.5 w-3.5" />
            New group
          </Button>
        </Link>
      </div>

      {retry.isError && (
        <p className="mb-2 text-xs text-danger">{(retry.error as Error).message}</p>
      )}

      {groups.isLoading && !groups.data ? (
        <Card>
          <CardContent className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading groups…
          </CardContent>
        </Card>
      ) : groups.isError ? (
        <Card>
          <CardContent className="p-4 text-sm text-danger">
            {(groups.error as Error).message}
          </CardContent>
        </Card>
      ) : !groups.data?.length ? (
        <Card>
          <CardContent className="p-8 text-center text-sm text-muted-foreground">
            <Layers className="mx-auto mb-2 h-6 w-6" />
            No groups yet. Select several saved searches and run them over one window.
            <div className="mt-3">
              <Link href="/groups/new">
                <Button size="sm">Create the first group</Button>
              </Link>
            </div>
          </CardContent>
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1050px] text-left text-xs">
              <thead className="border-b border-border bg-muted/50 text-[10px] text-muted-foreground">
                <tr>
                  <th className="px-3 py-2">
                    <SortHeader label="Group" sortKey="name" />
                  </th>
                  <th className="px-3 py-2">
                    <SortHeader label="Status" sortKey="status" />
                  </th>
                  <th className="px-3 py-2">
                    <SortHeader label="Window" sortKey="window" />
                  </th>
                  <th className="px-3 py-2">
                    <SortHeader label="Owner" sortKey="owner" />
                  </th>
                  <th className="w-[230px] px-3 py-2">
                    <SortHeader label="Progress" sortKey="progress" />
                  </th>
                  <th className="px-3 py-2 text-right">
                    <SortHeader label="Rows" sortKey="rows" />
                  </th>
                  <th className="w-[120px] px-3 py-2 text-right">
                    <span className="font-medium uppercase tracking-wider">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {sorted.map((group) => {
                  const pct = pctOf(group);
                  const meta = STATUS[group.status];
                  const failures = group.failed + group.canceled;
                  const retryingThis = retry.isPending && retry.variables === group.id;
                  return (
                    <tr
                      key={group.id}
                      className="border-b border-border/60 last:border-0 hover:bg-accent/30"
                    >
                      <td className="px-3 py-2">
                        <Link
                          href={`/groups/${group.id}`}
                          className="font-medium text-foreground hover:text-primary"
                        >
                          {group.name}
                        </Link>
                        <p className="mt-0.5 text-[10px] text-muted-foreground">
                          {groupSubline(group)}
                        </p>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1">
                          <Badge tone={meta.tone}>{meta.label}</Badge>
                          {group.is_preview && <Badge tone="neutral">preview</Badge>}
                          {group.parent_group_id != null && <Badge tone="neutral">retry</Badge>}
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2 font-mono text-[11px]">
                        {formatEpoch(group.start_epoch)} → {formatEpoch(group.end_epoch)} UTC
                      </td>
                      <td className="whitespace-nowrap px-3 py-2 text-[11px] text-muted-foreground">
                        {group.created_by ?? "—"}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex items-center gap-2">
                          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
                            <div
                              className={`h-full transition-all duration-300 ${barClass(group)}`}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="w-8 shrink-0 text-right font-mono text-[11px] text-muted-foreground">
                            {pct}%
                          </span>
                        </div>
                        <p className="mt-0.5 font-mono text-[10px] text-muted-foreground">
                          {countsLine(group)}
                        </p>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-[11px]">
                        {num(group.rows_written)}
                      </td>
                      <td className="px-3 py-2 text-right">
                        <div className="flex items-center justify-end gap-1.5">
                          {failures > 0 && (
                            <Button
                              size="sm"
                              variant="outline"
                              className="h-7 px-2 text-[11px]"
                              disabled={retryingThis}
                              onClick={() => retry.mutate(group.id)}
                              title="Re-run only failed and canceled searches as a new group"
                            >
                              {retryingThis ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <RefreshCw className="h-3 w-3" />
                              )}
                              Retry
                            </Button>
                          )}
                          <Link
                            href={`/groups/${group.id}`}
                            className="inline-flex h-7 w-7 items-center justify-center text-muted-foreground hover:text-foreground"
                            aria-label={`Open ${group.name}`}
                          >
                            <ArrowRight className="h-4 w-4" />
                          </Link>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
