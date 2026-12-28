/** A round step (1, 2 or 5 times a power of ten) that gives an axis up to `peak` about five lines. */
export function niceStep(peak: number): number {
  const raw = (peak > 0 ? peak : 1) / 5;
  const power = 10 ** Math.floor(Math.log10(raw));
  const lead = raw / power;
  return (lead <= 1 ? 1 : lead <= 2 ? 2 : lead <= 5 ? 5 : 10) * power;
}

/** The axis values from zero to the first round one that covers `peak`. */
export function ticksFor(peak: number): number[] {
  const step = niceStep(peak);
  const count = Math.max(1, Math.ceil(peak / step - 1e-9));
  return Array.from({ length: count + 1 }, (_, index) => index * step);
}

/** Where each month starts among the weeks, thinned so that `fit` labels have room. */
export function monthStarts(weeks: readonly string[], fit: number): { index: number; week: string }[] {
  const starts = weeks.flatMap((week, index) => (index > 0 && week.slice(0, 7) !== weeks[index - 1]?.slice(0, 7) ? [{ index, week }] : []));
  const every = Math.max(1, Math.ceil(starts.length / Math.max(1, fit)));
  return starts.filter((_, index) => index % every === 0);
}
