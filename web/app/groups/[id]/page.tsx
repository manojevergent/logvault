"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ChevronsUpDown,
  Download,
  Loader2,
  PencilLine,
  RefreshCw,
  X,
} from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import * as React from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { RerunGroupDialog } from "@/components/rerun-group-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  API_BASE,
  GroupDetail,
  GroupRerunInput,
  GroupStatus,
  Job,
  cancelGroup,
  getGroup,
  listIndexes,
  rerunGroup,
  retryGroup,
  setGroupMerge,
} from "@/lib/api";
import { Tz, formatEpoch, useTz } from "@/lib/time";

const GROUP_STATUS: Record<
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

const JOB_STATUS: Record<
  string,
  { label: string; tone: "neutral" | "success" | "warning" | "danger" | "info" }
> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Running", tone: "info" },
  paused: { label: "Paused", tone: "warning" },
  completed: { label: "Completed", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  canceled: { label: "Canceled", tone: "neutral" },
};

const num = (value: number) => value.toLocaleString("en-US");
const active = (group: GroupDetail) => group.status === "queued" || group.status === "running";

function fmtWhen(value: string | null | undefined, tz: Tz = "UTC"): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return `${date.toLocaleString("en-GB", {
    timeZone: tz === "IST" ? "Asia/Kolkata" : "UTC",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  })} ${tz}`;
}

function JobRow({
  job,
  source,
  customer,
}: {
  job: Job;
  source: string;
  customer: string;
}) {
  const meta = JOB_STATUS[job.status] ?? { label: job.status, tone: "neutral" as const };
  const label = job.filter_spec.label || `Job #${job.id}`;
  return (
    <tr className="border-b border-border/60 last:border-0 align-middle hover:bg-accent/30">
      <td className="px-3 py-1.5">
        <Link
          href={`/jobs/${job.id}`}
          className="text-xs font-medium text-primary hover:underline"
        >
          {label}
        </Link>
        <span className="ml-1.5 font-mono text-[10px] text-muted-foreground">#{job.id}</span>
      </td>
      <td className="max-w-[12rem] truncate px-3 py-1.5 text-[11px]" title={customer}>
        {customer}
      </td>
      <td className="whitespace-nowrap px-3 py-1.5 font-mono text-[10px] text-muted-foreground">
        {source}
      </td>
      <td className="whitespace-nowrap px-3 py-1.5">
        <Badge tone={meta.tone}>{meta.label}</Badge>
      </td>
      <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-[11px] tabular-nums">
        {num(job.rows_written)}
      </td>
      <td className="max-w-[18rem] px-3 py-1.5 text-[11px] text-danger">
        {job.error_message ? (
          <span className="line-clamp-1" title={job.error_message}>
            {job.error_message}
          </span>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </td>
      <td className="whitespace-nowrap px-3 py-1.5 text-right">
        {job.download_url ? (
          <a
            href={`${API_BASE}${job.download_url}`}
            className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline"
          >
            <Download className="h-3 w-3" />
            {job.output_format === "jsonl" ? "JSONL" : "CSV"}
          </a>
        ) : (
          <span className="text-[11px] text-muted-foreground">—</span>
        )}
      </td>
    </tr>
  );
}

type JobSortKey = "search" | "customer" | "source" | "status" | "rows";
const JOB_STATUS_ORDER: Record<string, number> = {
  running: 0,
  queued: 1,
  paused: 2,
  failed: 3,
  canceled: 4,
  completed: 5,
};

export default function GroupDetailPage() {
  const id = Number(useParams().id);
  const router = useRouter();
  const qc = useQueryClient();
  const [tz, setTz] = useTz();
  const [confirmCancel, setConfirmCancel] = React.useState(false);
  const [rerunOpen, setRerunOpen] = React.useState(false);
  const [sort, setSort] = React.useState<{ key: JobSortKey; dir: "asc" | "desc" } | null>(
    null
  );

  const group = useQuery({
    queryKey: ["group", id],
    queryFn: () => getGroup(id),
    // Poll only while the group is still moving. A finished group's page used to
    // poll forever, and each poll stats every job's output file on the volume
    // that also hosts pgdata.
    refetchInterval: (query) => {
      const data = query.state.data as GroupDetail | undefined;
      return data && active(data) ? 4_000 : false;
    },
    enabled: Number.isFinite(id),
  });
  const indexes = useQuery({ queryKey: ["indexes", ""], queryFn: () => listIndexes() });

  const cancel = useMutation({
    mutationFn: () => cancelGroup(id),
    onSuccess: () => {
      setConfirmCancel(false);
      qc.invalidateQueries({ queryKey: ["group", id] });
      qc.invalidateQueries({ queryKey: ["groups"] });
    },
  });
  const retry = useMutation({
    mutationFn: () => retryGroup(id),
    onSuccess: (created) => {
      qc.invalidateQueries({ queryKey: ["groups"] });
      router.push(`/groups/${created.id}`);
    },
  });
  const rerun = useMutation({
    mutationFn: (body: GroupRerunInput) => rerunGroup(id, body),
    onSuccess: (created) => {
      setRerunOpen(false);
      qc.invalidateQueries({ queryKey: ["groups"] });
      router.push(`/groups/${created.id}`);
    },
  });
  const merge = useMutation({
    mutationFn: () => setGroupMerge(id, true),
    onSuccess: (updated) => {
      qc.setQueryData(["group", id], updated);
      qc.invalidateQueries({ queryKey: ["groups"] });
    },
  });

  if (group.isLoading && !group.data) {
    return (
      <div className="mx-auto max-w-6xl px-4 py-5">
        <Card>
          <CardContent className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading group…
          </CardContent>
        </Card>
      </div>
    );
  }
  if (group.isError || !group.data) {
    return (
      <div className="mx-auto max-w-6xl px-4 py-5">
        <Card>
          <CardContent className="p-6 text-sm text-danger">
            {(group.error as Error)?.message ?? "Group not found."}
          </CardContent>
        </Card>
      </div>
    );
  }

  const data = group.data;
  const meta = GROUP_STATUS[data.status];
  const done = data.completed + data.failed + data.canceled;
  const pct = data.total_jobs ? Math.round((done / data.total_jobs) * 100) : 0;
  const failures = data.failed + data.canceled;
  const sourceFor = (job: Job) => {
    const ids = job.index_target_ids?.length ? job.index_target_ids : [job.index_target_id];
    const names = ids
      .map((id) => indexes.data?.find((item) => item.id === id)?.name)
      .filter(Boolean) as string[];
    return names.length ? `${names.join(", ")} · ${job.region_code}` : job.region_code;
  };

  const customerOf = (job: Job) => job.filter_spec.customer?.trim() || "(unassigned)";
  const sortedJobs = [...data.jobs];
  if (sort) {
    const sign = sort.dir === "asc" ? 1 : -1;
    sortedJobs.sort((a, b) => {
      let result = 0;
      switch (sort.key) {
        case "search":
          result = (a.filter_spec.label || `#${a.id}`).localeCompare(
            b.filter_spec.label || `#${b.id}`
          );
          break;
        case "customer":
          result = customerOf(a).localeCompare(customerOf(b));
          break;
        case "source":
          result = sourceFor(a).localeCompare(sourceFor(b));
          break;
        case "status":
          result =
            (JOB_STATUS_ORDER[a.status] ?? 99) - (JOB_STATUS_ORDER[b.status] ?? 99);
          break;
        case "rows":
          result = a.rows_written - b.rows_written;
          break;
      }
      return result * sign;
    });
  }

  function toggleJobSort(key: JobSortKey) {
    setSort((current) =>
      current?.key === key
        ? { key, dir: current.dir === "asc" ? "desc" : "asc" }
        : { key, dir: "asc" }
    );
  }

  function JobSortHeader({ label, sortKey }: { label: string; sortKey: JobSortKey }) {
    const activeSort = sort?.key === sortKey;
    return (
      <button
        type="button"
        className="inline-flex items-center gap-1 text-left font-medium uppercase tracking-wider hover:text-foreground"
        onClick={() => toggleJobSort(sortKey)}
      >
        {label}
        <ChevronsUpDown
          className={`h-3 w-3 ${activeSort ? "text-foreground" : "text-muted-foreground/60"}`}
        />
      </button>
    );
  }

  return (
    <div className="mx-auto max-w-[1500px] animate-fade-in px-4 py-3">
      <Link
        href="/groups"
        className="mb-1 inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-3 w-3" />
        Groups
      </Link>

      <div className="mb-2 flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-1.5">
            <h1 className="text-base font-semibold tracking-tight">{data.name}</h1>
            <Badge tone={meta.tone}>{meta.label}</Badge>
            {data.is_preview && <Badge tone="neutral">preview</Badge>}
            {data.parent_group_id != null && (
              <Link
                href={`/groups/${data.parent_group_id}`}
                className="text-[11px] text-primary hover:underline"
              >
                retry of #{data.parent_group_id}
              </Link>
            )}
          </div>
          <p className="mt-0.5 text-[11px] text-muted-foreground">
            {data.total_jobs} search{data.total_jobs === 1 ? "" : "es"} ·{" "}
            <button
              type="button"
              onClick={() => setTz(tz === "IST" ? "UTC" : "IST")}
              className="uppercase tracking-wide underline decoration-dotted underline-offset-2 hover:text-foreground"
              title={`Showing ${tz} — click to switch`}
            >
              {formatEpoch(data.start_epoch, tz)} → {formatEpoch(data.end_epoch, tz)} ({tz})
            </button>
            {data.created_by ? ` · ${data.created_by}` : ""} · {fmtWhen(data.created_at, tz)}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            variant="outline"
            size="sm"
            disabled={rerun.isPending || data.total_jobs === 0}
            onClick={() => setRerunOpen(true)}
            title="Re-run these searches with an edited window and settings"
          >
            <PencilLine className="h-3.5 w-3.5" />
            Re-run with edit
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={retry.isPending || failures === 0}
            onClick={() => retry.mutate()}
            title="Re-run only failed and canceled searches as a new group"
          >
            {retry.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            Retry failed{failures ? ` (${failures})` : ""}
          </Button>
          {active(data) && (
            <Button
              variant="outline"
              size="sm"
              className="border-danger/50 text-danger hover:bg-danger/10 hover:text-danger"
              onClick={() => setConfirmCancel(true)}
            >
              <X className="h-3.5 w-3.5" />
              Cancel group
            </Button>
          )}
          {data.merged_url && (
            <a href={`${API_BASE}${data.merged_url}`}>
              <Button size="sm" variant="outline">
                <Download className="h-3.5 w-3.5" />
                Merged {data.output_format === "jsonl" ? "JSONL" : "CSV"}
              </Button>
            </a>
          )}
          {data.merge_output && !data.merged_url && !active(data) && (
            <span className="text-[10px] text-muted-foreground">No merged output available</span>
          )}
          {data.merge_output && !data.merged_url && active(data) && (
            <span className="text-[10px] text-muted-foreground">Merged file when complete</span>
          )}
          {!data.merge_output && (
            <Button
              size="sm"
              variant="outline"
              disabled={merge.isPending || data.total_jobs === 0}
              onClick={() => merge.mutate()}
              title="Enable a single merged download for all searches in this group"
            >
              <Download className="h-3.5 w-3.5" />
              Merge searches
            </Button>
          )}
          <Link href="/groups/new">
            <Button size="sm">New group</Button>
          </Link>
        </div>
      </div>

      {retry.isError && (
        <p className="mb-2 text-xs text-danger">{(retry.error as Error).message}</p>
      )}
      {merge.isError && (
        <p className="mb-2 text-xs text-danger">{(merge.error as Error).message}</p>
      )}

      <Card className="mb-2">
        <CardContent className="space-y-1.5 px-3 py-2">
          <div className="flex flex-wrap items-baseline gap-x-5 gap-y-1">
            {[
              ["Searches", num(data.total_jobs)],
              ["Completed", num(data.completed)],
              ["Failed", num(data.failed)],
              ["Running", num(data.running)],
              ["Queued", num(data.queued)],
              ["Rows", num(data.rows_written)],
            ].map(([label, value]) => (
              <div key={label} className="flex items-baseline gap-1.5">
                <p className="text-[10px] uppercase tracking-wider text-muted-foreground">
                  {label}
                </p>
                <p className="text-sm font-semibold tabular-nums">{value}</p>
              </div>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <div className="h-1.5 w-full overflow-hidden bg-muted">
              <div
                className={`h-full transition-all duration-300 ${
                  data.status === "failed"
                    ? "bg-danger"
                    : data.status === "partial"
                      ? "bg-warning"
                      : "bg-success"
                }`}
                style={{ width: `${pct}%` }}
              />
            </div>
            <span className="w-9 shrink-0 text-right font-mono text-[10px] text-muted-foreground">
              {pct}%
            </span>
          </div>
          {data.is_preview && (
            <p className="text-[11px] text-muted-foreground">
              Preview group: each job sampled the newest part of the window (up to 100 rows). Run a
              full group for complete extracts.
            </p>
          )}
        </CardContent>
      </Card>

      <Card className="mb-2 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[980px] text-left text-xs">
            <thead className="border-b border-border bg-muted/50 text-[10px] text-muted-foreground">
              <tr>
                <th className="px-3 py-2">
                  <JobSortHeader label="Search" sortKey="search" />
                </th>
                <th className="px-3 py-2">
                  <JobSortHeader label="Customer" sortKey="customer" />
                </th>
                <th className="px-3 py-2">
                  <JobSortHeader label="Source" sortKey="source" />
                </th>
                <th className="px-3 py-2">
                  <JobSortHeader label="Status" sortKey="status" />
                </th>
                <th className="px-3 py-2 text-right">
                  <JobSortHeader label="Rows" sortKey="rows" />
                </th>
                <th className="px-3 py-2 font-medium uppercase tracking-wider">Error</th>
                <th className="px-3 py-2 text-right font-medium uppercase tracking-wider">
                  Download
                </th>
              </tr>
            </thead>
            <tbody>
              {sortedJobs.map((job) => (
                <JobRow
                  key={job.id}
                  job={job}
                  source={sourceFor(job)}
                  customer={customerOf(job)}
                />
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <p className="mt-1.5 text-[10px] leading-4 text-muted-foreground">
        Each search runs as its own job against its saved index; Retry failed re-runs only
        failed/canceled searches, Re-run with edit repeats any selection over a new window. Cancel
        stops active jobs and keeps partial output; the original group stays intact.
      </p>

      <RerunGroupDialog
        open={rerunOpen}
        group={data}
        tz={tz}
        pending={rerun.isPending}
        error={rerun.isError ? (rerun.error as Error).message : null}
        onSubmit={(body) => rerun.mutate(body)}
        onCancel={() => {
          if (!rerun.isPending) {
            setRerunOpen(false);
            rerun.reset();
          }
        }}
      />

      <ConfirmDialog
        open={confirmCancel}
        title="Cancel this group?"
        description={
          <>
            <p>
              <strong className="text-foreground">{data.name}</strong>
            </p>
            <p>
              {data.running + data.queued} queued or running job
              {data.running + data.queued === 1 ? "" : "s"} will be canceled. Completed files are
              kept, and partial output from stopped jobs remains downloadable.
            </p>
            <p className="text-danger">Completed searches are not affected.</p>
          </>
        }
        confirmLabel="Cancel group"
        pending={cancel.isPending}
        error={cancel.isError ? (cancel.error as Error).message : null}
        onConfirm={() => cancel.mutate()}
        onCancel={() => {
          if (!cancel.isPending) {
            setConfirmCancel(false);
            cancel.reset();
          }
        }}
      />
    </div>
  );
}
