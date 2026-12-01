export interface UnmatchedMetrics {
  daily?: Record<string, Partial<{ views: number; likes: number; shares: number; saves: number }>>;
  totals?: Record<string, number>;
}

export function unmatchedMetricsSummary(metrics: UnmatchedMetrics | null | undefined): {
  views: number; likes: number; shares: number; saves: number;
} {
  const totals = { views: 0, likes: 0, shares: 0, saves: 0 };
  for (const day of Object.values(metrics?.daily ?? {})) {
    totals.views += day.views ?? 0;
    totals.likes += day.likes ?? 0;
    totals.shares += day.shares ?? 0;
    totals.saves += day.saves ?? 0;
  }
  return totals;
}

export function assignDisabled(contentId: string): boolean {
  return !contentId.trim();
}
