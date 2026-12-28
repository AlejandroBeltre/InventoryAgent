import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { ForecastHistoryWeek, ForecastPeriod } from "../api/types";
import { quantityText } from "../i18n/decimals";
import { formatDate, formatMonth, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { monthStarts, ticksFor } from "./chartScale";
import { expectedQuantity } from "./forecastText";

interface ForecastChartProps {
  /** Weekly sales, oldest first, as far back as they should show. */
  history: readonly ForecastHistoryWeek[];
  /** The forecast weeks that follow. At least one. */
  periods: readonly ForecastPeriod[];
  /** The stock unit's code. */
  unit: string;
}

interface Point {
  mark: "past" | "median" | "none";
  value: number;
  text: string;
  label: string;
}

const DEFAULT_WIDTH = 640;
const MIN_WIDTH = 280;
const NARROW = 520;
const LEFT = 48;
const RIGHT = 12;
const TOP = 12;
const BOTTOM = 30;
const MONTH_LABEL = 58;
const TIP_GAP = 14;

/** The width of an element, followed while it changes. */
function useWidth(): [React.RefObject<HTMLDivElement | null>, number] {
  const host = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  useEffect(() => {
    const element = host.current;
    if (element === null || typeof ResizeObserver === "undefined") {
      return undefined;
    }
    const observer = new ResizeObserver(([entry]) => {
      if (entry !== undefined) {
        setWidth(Math.max(MIN_WIDTH, Math.floor(entry.contentRect.width)));
      }
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, []);
  return [host, width];
}

/**
 * Past weekly sales, then the forecast: the middle as a line, low to high as a band. Weeks out of
 * stock are shaded. Pointer or arrow keys show the values of one week. Put the same numbers in a
 * table beside it. Quantities become JavaScript numbers here only to place them on the screen.
 */
export function ForecastChart({ history, periods, unit }: ForecastChartProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [host, width] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  /** The keyboard moved the marker: read the week out. A pointer never does. */
  const [spoken, setSpoken] = useState(false);

  const past = history.length;
  const weeks = [...history.map((week) => week.week_start), ...periods.map((week) => week.week_start)];
  const count = weeks.length;
  const height = width < NARROW ? 240 : 300;
  const floor = height - BOTTOM;
  const step = (width - LEFT - RIGHT) / count;
  const ticks = ticksFor(Math.max(...history.map((week) => Number(week.sold)), ...periods.map((week) => Number(week.high))));
  const top = ticks.at(-1) ?? 1;
  const x = (index: number): number => LEFT + (index + 0.5) * step;
  const y = (value: number): number => TOP + (floor - TOP) * (1 - value / top);
  const line = (values: readonly string[], from: number): string => values.map((value, index) => `${index === 0 ? "M" : "L"}${x(from + index).toFixed(1)} ${y(Number(value)).toFixed(1)}`).join("");
  const band = `${line(periods.map((week) => week.high), past)}${periods
    .map((week, index) => `L${x(past + index).toFixed(1)} ${y(Number(week.low)).toFixed(1)}`)
    .reverse()
    .join("")}Z`;
  const months = monthStarts(weeks, (width - LEFT - RIGHT) / MONTH_LABEL).filter(({ index }) => x(index) < width - 24);

  // Another range or item can be shorter than the week that was marked.
  const marked = at === null || at >= count ? null : at;
  const isOut = (index: number): boolean => history[index]?.state === "stockout";
  const pointsAt = (index: number): Point[] => {
    const sold = history[index]?.sold;
    if (sold !== undefined) {
      return [{ mark: "past", value: Number(sold), text: quantityText(t, language, sold, unit), label: t("forecast.sold") }];
    }
    const week = periods[index - past];
    return week === undefined
      ? []
      : (["high", "median", "low"] as const).map((key) => ({
          mark: key === "median" ? "median" : "none",
          value: Number(week[key]),
          text: expectedQuantity(t, language, week[key], unit),
          label: t(`forecast.${key}`),
        }));
  };
  const points = marked === null ? [] : pointsAt(marked);
  const weekText = marked === null ? "" : `${t("forecast.week_of")} ${formatDate(weeks[marked] ?? "", language)}`;
  const outText = marked !== null && isOut(marked) ? t("forecast.legend_stockout") : null;

  const move = (index: number, speak: boolean): void => {
    setAt(Math.min(count - 1, Math.max(0, index)));
    setSpoken(speak);
  };
  const onKeyDown = (event: React.KeyboardEvent): void => {
    if (event.key === "Escape") {
      setAt(null);
      return;
    }
    const from = marked ?? past;
    const target = { ArrowRight: from + 1, ArrowLeft: from - 1, Home: 0, End: count - 1 }[event.key];
    if (target !== undefined) {
      event.preventDefault();
      move(target, true);
    }
  };
  const onRight = marked !== null && x(marked) > width / 2;

  return (
    <>
      <ul className="legend">
        <li><i className="k past" />{t("forecast.legend_past")}</li>
        <li><i className="k median" />{t("forecast.legend_median")}</li>
        <li><i className="k band" />{t("forecast.legend_range")}</li>
        {history.some((_, index) => isOut(index)) ? <li><i className="k out" />{t("forecast.legend_stockout")}</li> : null}
      </ul>
      <div className="chart" ref={host}>
        <svg
          viewBox={`0 0 ${String(width)} ${String(height)}`}
          width={width}
          height={height}
          role="img"
          tabIndex={0}
          aria-label={t("forecast.chart_summary", { from: formatDate(weeks[0] ?? "", language), to: formatDate(weeks[Math.max(0, past - 1)] ?? "", language), weeks: periods.length })}
          onPointerMove={(event) => {
            const box = event.currentTarget.getBoundingClientRect();
            move(Math.floor((event.clientX - box.left - LEFT) / step), false);
          }}
          onPointerLeave={(event) => {
            if (document.activeElement !== event.currentTarget) {
              setAt(null);
            }
          }}
          onFocus={() => {
            if (marked === null) {
              move(past, true);
            }
          }}
          onBlur={() => {
            setAt(null);
          }}
          onKeyDown={onKeyDown}
        >
          {history.map((week, index) => (isOut(index) ? <rect key={week.week_start} className="out" x={LEFT + index * step} y={TOP} width={step} height={floor - TOP} shapeRendering="crispEdges" /> : null))}
          {ticks.map((tick) => (
            <g key={tick}>
              <line className="grid" x1={LEFT} x2={width - RIGHT} y1={y(tick)} y2={y(tick)} />
              <text className="tick" textAnchor="end" x={LEFT - 8} y={y(tick) + 4}>
                {formatNumber(tick, language, { maximumSignificantDigits: 3, notation: tick >= 100_000 ? "compact" : "standard" })}
              </text>
            </g>
          ))}
          {months.map(({ index, week }) => (
            <text key={week} className="tick" textAnchor="middle" x={x(index)} y={height - 8}>
              {formatMonth(week, language)}
            </text>
          ))}
          <path className="band" d={band} />
          <line className="now" x1={LEFT + past * step} x2={LEFT + past * step} y1={TOP} y2={floor} />
          <path className="past" d={line(history.map((week) => week.sold), 0)} />
          <path className="median" d={line(periods.map((week) => week.median), past)} />
          {marked === null ? null : (
            <g>
              <line className="cross" x1={x(marked)} x2={x(marked)} y1={TOP} y2={floor} />
              {points.map((point) => (
                <circle key={point.label} className={`dot ${point.mark === "past" ? "past" : "median"}`} r={point.mark === "none" ? 3 : 4.5} cx={x(marked)} cy={y(point.value)} />
              ))}
            </g>
          )}
        </svg>
        {marked === null ? null : (
          <div className="tip" style={onRight ? { right: width - x(marked) + TIP_GAP } : { left: x(marked) + TIP_GAP }}>
            <p>{weekText}</p>
            {points.map((point) => (
              <div key={point.label}>
                <i className={`k ${point.mark}`} />
                <b>{point.text}</b> {point.label}
              </div>
            ))}
            {outText === null ? null : <div><i className="k out" />{outText}</div>}
          </div>
        )}
        <p className="sr-only" aria-live="polite">
          {spoken && marked !== null ? [weekText, ...points.map((point) => `${point.text} ${point.label}`), ...(outText === null ? [] : [outText])].join(", ") : null}
        </p>
      </div>
    </>
  );
}
