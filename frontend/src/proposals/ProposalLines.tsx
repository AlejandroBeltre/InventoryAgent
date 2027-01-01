import type React from "react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { getForecast } from "../api/forecasts";
import type { CurrencyCode, ProposalLine, RecentCancellation } from "../api/types";
import { Banner } from "../components/Banner";
import { Icon } from "../components/Icon";
import { NOTHING, QuantityCell } from "../data/cells";
import { useLoad } from "../data/useLoad";
import { Badge, TierBadge } from "../forecasts/badges";
import { ForecastChart } from "../forecasts/ForecastChart";
import { ForecastWeeks } from "../forecasts/WeekTable";
import { formatDecimal, quantityText } from "../i18n/decimals";
import { formatDate, formatDay, formatNumber } from "../i18n/format";
import { unitWord } from "../i18n/units";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner, LoadingState } from "../shell/States";
import { sameQuantity } from "./editRules";
import { SeverityBadge, Total, UnitCost } from "./parts";
import type { Flag } from "./risk";

/** Weeks of past sales in the chart, as the forecast page shows first. */
const HISTORY_WEEKS = 52;

interface ProposalLinesProps {
  lines: readonly ProposalLine[];
  flags: readonly Flag[];
  currency: CurrencyCode | null;
  cancellations: readonly RecentCancellation[];
  /** Beside the heading. */
  action: React.ReactNode;
}

/** The items of the order. One shows its reasoning at a time, first the first one with a flag. */
export function ProposalLines({ lines, flags, currency, cancellations, action }: ProposalLinesProps): React.JSX.Element {
  const { t } = useTranslation();
  const [open, setOpen] = useState<number | null>(() => (lines.find((line) => flags.some((flag) => flag.line === line.id)) ?? lines[0])?.id ?? null);
  return (
    <section className="card" aria-labelledby="lines-title">
      <div className="cardhead">
        <h2 id="lines-title">{t("proposal.lines_title")}</h2>
        {action}
      </div>
      <ul className="lines">
        {lines.map((line) => (
          <Line
            key={line.id}
            line={line}
            flags={flags.filter((flag) => flag.line === line.id)}
            currency={currency}
            cancellations={cancellations.filter((each) => each.item === line.item)}
            open={open === line.id}
            onToggle={() => {
              setOpen((current) => (current === line.id ? null : line.id));
            }}
          />
        ))}
      </ul>
    </section>
  );
}

interface LineProps {
  line: ProposalLine;
  flags: readonly Flag[];
  currency: CurrencyCode | null;
  cancellations: readonly RecentCancellation[];
  open: boolean;
  onToggle: () => void;
}

function Line({ line, flags, currency, cancellations, open, onToggle }: LineProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const proposed = proposedBefore(line);
  const bodyId = `reasoning-${String(line.id)}`;
  return (
    <li className="line">
      <div className="linehead">
        <div className="linename">
          <h3>{line.item_name}</h3>
          <p>
            <span className="mono">{line.item_sku}</span>{" "}
            <span className="pills">
              <PlanBadges line={line} />
              {proposed === null ? null : <Badge kind="info" text={t("proposal.edited_quantity")} />}
              {flags.map((flag) => (
                <SeverityBadge key={flag.key} severity={flag.severity} />
              ))}
            </span>
          </p>
        </div>
        <dl className="linenums">
          <div>
            <dt>{t("proposal.quantity")}</dt>
            <dd>
              <b>
                <QuantityCell value={line.quantity} unit={line.stock_unit} />
              </b>
              {proposed === null ? null : <span className="sub">{t("proposal.edit_proposed", { quantity: quantityText(t, language, proposed, line.stock_unit) })}</span>}
            </dd>
          </div>
          <div>
            <dt>{t("proposal.unit_cost")}</dt>
            <dd>
              <UnitCost value={line.unit_cost} currency={currency} />
            </dd>
          </div>
          <div>
            <dt>{t("proposal.amount")}</dt>
            <dd>
              <Total value={line.amount} currency={currency} />
            </dd>
          </div>
        </dl>
      </div>
      <CancelledBefore entries={cancellations} />
      <button type="button" className="btn btn-quiet" aria-expanded={open} aria-controls={bodyId} onClick={onToggle}>
        <Icon name={open ? "expand_less" : "expand_more"} />
        {t(open ? "proposal.hide_reasoning" : "proposal.show_reasoning")}
        <span className="sr-only">: {line.item_name}</span>
      </button>
      <div id={bodyId} hidden={!open} className="linebody">
        {open ? <Reasoning line={line} /> : null}
      </div>
    </li>
  );
}

/** What the system proposed, when a person changed the quantity since. Null when it is still that. */
function proposedBefore({ quantity, plan }: ProposalLine): string | null {
  const proposed = plan.numbers?.quantity;
  return proposed === undefined || sameQuantity(proposed, quantity) ? null : proposed;
}

/** The item was in orders that a person cancelled not long ago. Information, and no risk flag. */
function CancelledBefore({ entries }: { entries: readonly RecentCancellation[] }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [first] = entries;
  if (first === undefined) {
    return null;
  }
  return (
    <Banner kind="info" role="note" className="linenote">
      {entries.length === 1 ? (
        <CancelledEntry entry={first} text="proposal.recent_one" />
      ) : (
        <>
          <p>{t("proposal.recent_many", { count: formatNumber(entries.length, language) })}</p>
          <ul>
            {entries.map((entry) => (
              <li key={entry.proposal}>
                <CancelledEntry entry={entry} text="proposal.recent_entry" />
              </li>
            ))}
          </ul>
        </>
      )}
    </Banner>
  );
}

function CancelledEntry({ entry, text }: { entry: RecentCancellation; text: "proposal.recent_one" | "proposal.recent_entry" }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  return (
    <>
      {/* The unit of that order: the item may have another one since. */}
      <p>{t(text, { date: formatDay(entry.cancelled_at, language), quantity: quantityText(t, language, entry.quantity, entry.stock_unit) })}</p>
      {entry.cancelled_from === "ordered" ? (
        <p>
          <b>{t("proposal.recent_ordered")}</b>
        </p>
      ) : null}
      <p className="why">{t("proposal.recent_reason", { reason: entry.reason })}</p>
      <p>
        <Link to={`/proposals/${String(entry.proposal)}`}>{t("proposal.number", { id: entry.proposal })}</Link>
      </p>
    </>
  );
}

/** How the quantity was planned, and what to know about the data behind it. */
function PlanBadges({ line: { plan } }: { line: ProposalLine }): React.JSX.Element {
  const { t } = useTranslation();
  const { source, inputs } = plan;
  const inconsistent = inputs.inconsistent_stock === true || inputs.tier_status === "INCONSISTENT_STOCK";
  return (
    <>
      {source === "manual_rule" ? <Badge kind="info" text={t("proposal.manual_rule")} help={t("proposal.manual_rule_help")} /> : inputs.tier === null ? null : <TierBadge tier={inputs.tier} />}
      {inputs.low_confidence === true ? <Badge kind="warning" text={t("badge.low_confidence")} /> : null}
      {inconsistent ? <Badge kind="warning" text={t("forecast.status_stock")} help={t("forecast.status_stock_help")} /> : null}
    </>
  );
}

function Reasoning({ line }: { line: ProposalLine }): React.JSX.Element {
  const { t } = useTranslation();
  const { inputs, formula_version: formula, source, forecast } = line.plan;
  const { language } = useLanguage();
  const lead = inputs.lead_time_days ?? NOTHING;
  return (
    <>
      <h4>{t("proposal.why_quantity")}</h4>
      {proposedBefore(line) === null ? null : (
        <p>
          <b>{t("proposal.edited_reasoning", { quantity: quantityText(t, language, line.quantity, line.stock_unit) })}</b>
        </p>
      )}
      <Calculation line={line} />
      <p className="explain">{line.explanation}</p>
      {source === "forecast" && forecast !== null ? <LineForecast id={forecast} unit={line.stock_unit} /> : null}
      <p className="hint">
        {source === "manual_rule"
          ? t("proposal.made_with_rule", { lead, formula })
          : t("proposal.made_with", { lead, review: inputs.review_period_days, model: inputs.model ?? NOTHING, formula })}
      </p>
    </>
  );
}

/** The plan step by step, with the numbers as they were stored: nothing is computed here. */
function Calculation({ line }: { line: ProposalLine }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { inputs, numbers, source } = line.plan;
  if (numbers === null) {
    return null; // a line is only made from a plan with numbers
  }
  const day = (iso: string | null): string => (iso === null ? NOTHING : formatDate(iso, language));
  const steps: { name: string; value: string | null; strong?: boolean }[] = [
    ...(source === "manual_rule"
      ? [
          { name: t("proposal.calc.minimum"), value: inputs.min_stock },
          { name: t("proposal.calc.maximum"), value: inputs.max_stock },
        ]
      : [
          { name: t("proposal.calc.expected", { from: day(numbers.demand_from), to: day(numbers.demand_to) }), value: numbers.expected_demand },
          { name: t("proposal.calc.needed", { level: formatNumber(Number(inputs.service_level), language, { style: "percent", maximumFractionDigits: 1 }) }), value: numbers.reorder_point },
        ]),
    { name: t("proposal.calc.on_hand", { date: day(inputs.count_date) }), value: inputs.on_hand },
    { name: t("proposal.calc.on_order"), value: inputs.on_order },
    { name: t("proposal.calc.missing"), value: numbers.shortage, strong: true },
    {
      name: t("proposal.calc.order", {
        packs: formatNumber(numbers.packs, language),
        pack: formatDecimal(line.pack_size, language),
        moq: inputs.moq === null ? NOTHING : formatDecimal(inputs.moq, language),
      }),
      value: numbers.quantity,
      strong: true,
    },
    ...(numbers.above_maximum === null || Number(numbers.above_maximum) === 0 ? [] : [{ name: t("proposal.calc.above_max"), value: numbers.above_maximum }]),
  ];
  return (
    <table className="calc">
      <caption className="sr-only">{t("proposal.why_quantity")}</caption>
      <tbody>
        {steps.map(({ name, value, strong }) => (
          <tr key={name} className={strong === true ? "strong" : undefined}>
            <th scope="row">{name}</th>
            <td className="num">{value === null ? NOTHING : quantityText(t, language, value, line.stock_unit)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** The forecast that the line was planned from, not the item's current one. */
function LineForecast({ id, unit }: { id: number; unit: string }): React.JSX.Element {
  const { t } = useTranslation();
  const { data, error, reload } = useLoad(useCallback((signal: AbortSignal) => getForecast(id, signal), [id]));
  if (error !== null) {
    return <LoadFailedBanner error={error} onRetry={reload} />;
  }
  if (data === null) {
    return <LoadingState />;
  }
  return (
    <>
      <h4>{t("forecast.chart_title", { unit: unitWord(t, unit, "2") })}</h4>
      <ForecastChart history={data.history.slice(-HISTORY_WEEKS)} periods={data.periods} unit={unit} />
      <details>
        <summary>{t("forecast.weeks_title")}</summary>
        <ForecastWeeks forecast={data} />
      </details>
    </>
  );
}
