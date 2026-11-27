import React, { useMemo, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  AlertTriangle,
  ArrowRight,
  BookmarkCheck,
  BookmarkPlus,
  Building2,
  CheckCircle2,
  Download,
  ExternalLink,
  FileText,
  GitBranch,
  HelpCircle,
  Printer,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import { getExportMarkdownUrl } from '../api/client';
import {
  AUTHORITY_META,
  HYPOTHESIS_META,
  type InvestigationDossier,
  type OperatingMode,
  type ProvenanceTier,
} from '../types/api';

/**
 * Converts standalone inline `[C1]`, `[C2]` citation markers inside markdown text
 * into clickable internal links `[[C1]](#citation-C1)` without breaking existing links.
 */
export function linkifyInlineCitations(markdown: string): string {
  if (!markdown) return '';
  return markdown.replace(/(?<!\[)\[(C\d+)\](?!\()/g, '[[$1]](#citation-$1)');
}

function certaintyBadge(level: InvestigationDossier['certainty_level']): {
  label: string;
  classes: string;
} {
  switch (level) {
    case 'high':
      return {
        label: 'High Evidentiary Certainty',
        classes: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
      };
    case 'moderate':
      return {
        label: 'Moderate / Corroborated Certainty',
        classes: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300',
      };
    case 'low_ambiguous':
    default:
      return {
        label: 'Low / Ambiguous — Field Verification Needed',
        classes: 'border-amber-500/40 bg-amber-500/15 text-amber-300',
      };
  }
}

function statusPillClass(status: string): string {
  switch (status) {
    case 'leading':
      return 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200';
    case 'plausible':
      return 'border-sky-500/30 bg-sky-500/10 text-sky-300';
    case 'downgraded':
      return 'border-amber-500/30 bg-amber-500/10 text-amber-300';
    case 'ruled_out':
    default:
      return 'border-slate-700 bg-slate-900 text-slate-400';
  }
}

export interface DossierViewProps {
  investigationId: string;
  stationName: string;
  city: string;
  anchorTs: string;
  operatingMode: OperatingMode;
  dossier: InvestigationDossier | null;
  provenanceTier: ProvenanceTier;
  pinnedPrecedentId?: string | null;
  onPinToCasebook: () => Promise<void> | void;
  isPinning?: boolean;
}

export const DossierView: React.FC<DossierViewProps> = ({
  investigationId,
  stationName,
  city,
  anchorTs,
  operatingMode,
  dossier,
  provenanceTier,
  pinnedPrecedentId,
  onPinToCasebook,
  isPinning = false,
}) => {
  const [highlightedCitationId, setHighlightedCitationId] = useState<string | null>(null);

  const enrichedMarkdown = useMemo(
    () => linkifyInlineCitations(dossier?.executive_summary_markdown ?? ''),
    [dossier?.executive_summary_markdown],
  );

  if (!dossier) {
    return (
      <section
        aria-label="Investigation Dossier Placeholder"
        className="no-print rounded-xl border border-dashed border-slate-800 bg-slate-900/40 p-6 text-center"
      >
        <FileText className="mx-auto h-7 w-7 text-slate-600" />
        <h2 className="mt-2 text-sm font-semibold text-slate-300">
          Citation-Backed Forensic Dossier
        </h2>
        <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-slate-500">
          Once the autonomous investigation completes, the full evidence matrix, inline{' '}
          <span className="font-kannada-safe text-slate-400">ಕನ್ನಡ + English</span> citations,
          unresolved field questions, authority routing, Casebook pinning, and{' '}
          <code className="font-mono">.md</code> / <code className="font-mono">.pdf</code> export
          controls will appear here.
        </p>
      </section>
    );
  }

  const cert = certaintyBadge(dossier.certainty_level);
  const isCurated = provenanceTier === 'curated';
  const mdExportHref = getExportMarkdownUrl(investigationId);

  return (
    <section
      aria-label="Completed Citation-Backed Investigation Dossier"
      className="print-dossier font-kannada-safe rounded-xl border border-slate-800/90 bg-slate-900/80 shadow-2xl"
    >
      {/* Print-Only Formal Regulatory Header (Rendered in window.print() A4 PDF) */}
      <div className="print-only border-b-2 border-slate-800 pb-3 mb-4">
        <div className="text-xs font-bold uppercase tracking-wider text-slate-600">
          Karnataka Air-Quality Anomaly Investigator · KSPCB / CPCB Advisory Dossier
        </div>
        <h1 className="mt-1 text-xl font-bold text-slate-900">
          {stationName} ({city}) — Forensic Anomaly Report
        </h1>
        <div className="mt-1 font-mono text-xs text-slate-700">
          Investigation ID: {investigationId} | Anchor T (UTC): {anchorTs} | Mode: {operatingMode} |
          Provenance: {provenanceTier}
        </div>
      </div>

      {/* Top Action & Provenance Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-slate-800/80 bg-slate-950/85 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${cert.classes}`}
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            <span>{cert.label}</span>
          </span>

          <span
            data-testid="dossier-provenance-badge"
            className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
              isCurated
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                : 'border-sky-500/40 bg-sky-500/15 text-sky-300'
            }`}
          >
            {isCurated ? (
              <>
                <ShieldCheck className="h-3.5 w-3.5" />
                <span>Curated Precedent</span>
              </>
            ) : (
              <>
                <Sparkles className="h-3.5 w-3.5" />
                <span>Agent-Inferred</span>
              </>
            )}
          </span>
        </div>

        {/* 1-Click Casebook Pin + .md & .pdf Export Controls (FR-UI-06, FR-UI-07) */}
        <div className="no-print flex flex-wrap items-center gap-2">
          <button
            type="button"
            data-testid="pin-casebook-btn"
            disabled={isCurated || isPinning}
            onClick={() => {
              void onPinToCasebook();
            }}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
              isCurated
                ? 'cursor-default border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                : 'border-emerald-500/50 bg-emerald-500/20 text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-60'
            }`}
          >
            {isCurated ? (
              <>
                <BookmarkCheck className="h-3.5 w-3.5 text-emerald-300" />
                <span>
                  Pinned to Curated Casebook
                  {pinnedPrecedentId ? ` (${pinnedPrecedentId.slice(0, 12)})` : ''}
                </span>
              </>
            ) : (
              <>
                <BookmarkPlus className="h-3.5 w-3.5 text-emerald-300" />
                <span>{isPinning ? 'Pinning…' : 'Pin to Precedent Casebook'}</span>
              </>
            )}
          </button>

          <a
            href={mdExportHref}
            download={`karnataka_aq_dossier_${investigationId}.md`}
            data-testid="export-md-link"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-slate-600 hover:bg-slate-800"
          >
            <Download className="h-3.5 w-3.5 text-cyan-400" />
            <span>Download .md</span>
          </a>

          <button
            type="button"
            data-testid="export-pdf-btn"
            onClick={() => {
              if (typeof window !== 'undefined' && typeof window.print === 'function') {
                window.print();
              }
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/25"
          >
            <Printer className="h-3.5 w-3.5 text-cyan-300" />
            <span>Export .pdf</span>
          </button>
        </div>
      </div>

      <div className="space-y-5 p-4 sm:p-5">
        {/* 1. Headline Conclusion & Executive Summary Markdown */}
        <div className="print-avoid-break space-y-2.5">
          <div className="text-[11px] font-semibold uppercase tracking-wider text-cyan-400">
            Approximate / Corroborated Forensic Conclusion (BR-06)
          </div>
          <h2 className="font-kannada-safe text-base font-bold leading-snug text-slate-100 sm:text-lg">
            {dossier.headline_conclusion}
          </h2>

          <div className="print-surface rounded-lg border border-slate-800 bg-slate-950/75 p-3.5 text-xs leading-relaxed text-slate-200 sm:text-[13px]">
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                p: ({ children }) => <p className="mb-2.5 last:mb-0">{children}</p>,
                ul: ({ children }) => <ul className="mb-2.5 list-disc space-y-1 pl-5">{children}</ul>,
                ol: ({ children }) => (
                  <ol className="mb-2.5 list-decimal space-y-1 pl-5">{children}</ol>
                ),
                a: ({ href, children }) => {
                  if (href?.startsWith('#citation-')) {
                    const cid = href.replace('#citation-', '');
                    return (
                      <a
                        href={href}
                        onClick={() => setHighlightedCitationId(cid)}
                        className="mx-0.5 inline-flex items-center rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.2 font-mono text-[11px] font-semibold text-cyan-300 no-underline hover:bg-cyan-500/30"
                      >
                        {children}
                      </a>
                    );
                  }
                  return (
                    <a
                      href={href}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="print-citation-link text-cyan-300 underline hover:text-cyan-200"
                    >
                      {children}
                    </a>
                  );
                },
              }}
            >
              {enrichedMarkdown}
            </ReactMarkdown>
          </div>
        </div>

        {/* 2. Direction Pivot Audit Trail (Preserved in Print-to-PDF per FR-RPT-05) */}
        {dossier.direction_pivots && dossier.direction_pivots.length > 0 && (
          <div className="print-avoid-break space-y-2">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-amber-300">
              <GitBranch className="h-4 w-4 text-amber-400" />
              <span>Recorded Direction Pivots ({dossier.direction_pivots.length})</span>
            </h3>
            <div className="space-y-2">
              {dossier.direction_pivots.map((piv) => (
                <div
                  key={piv.pivot_id}
                  className="print-surface rounded-lg border border-amber-500/35 bg-amber-500/10 p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2 font-semibold text-amber-200">
                    <span>
                      {HYPOTHESIS_META[piv.from_hypothesis]?.label ?? piv.from_hypothesis}
                    </span>
                    <ArrowRight className="h-3.5 w-3.5" />
                    <span>
                      {HYPOTHESIS_META[piv.to_hypothesis]?.label ?? piv.to_hypothesis}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-amber-300/90">
                      {piv.checkpoint} · {piv.trigger_source}
                    </span>
                  </div>
                  <p className="mt-1 text-slate-200">{piv.rationale}</p>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 3. Competing Hypothesis Evidence Matrix */}
        <div className="space-y-2.5">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Hypothesis Evidence Matrix
          </h3>
          <div className="space-y-2.5">
            {dossier.hypotheses.map((hyp) => (
              <div
                key={hyp.hypothesis_id}
                data-testid={`matrix-row-${hyp.hypothesis_id}`}
                className="print-avoid-break print-surface rounded-lg border border-slate-800 bg-slate-950/75 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-slate-100">
                      {hyp.label || HYPOTHESIS_META[hyp.hypothesis_id]?.label || hyp.hypothesis_id}
                    </span>
                    <span
                      className={`rounded-full border px-2 py-0.5 font-mono text-[10px] uppercase ${statusPillClass(
                        hyp.status,
                      )}`}
                    >
                      {hyp.status.replace('_', ' ')}
                    </span>
                  </div>

                  <div className="font-mono text-[11px] text-slate-300">
                    Prob: <strong className="text-cyan-300">{(hyp.probability * 100).toFixed(0)}%</strong>{' '}
                    · Support: {(hyp.independent_support * 100).toFixed(0)}%
                  </div>
                </div>

                <div className="mt-2 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <div>
                    <div className="text-[10.5px] font-semibold text-emerald-400">
                      Supporting Evidence
                    </div>
                    {hyp.supporting_evidence.length === 0 ? (
                      <p className="mt-0.5 text-[11px] text-slate-500">None recorded.</p>
                    ) : (
                      <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-slate-300">
                        {hyp.supporting_evidence.map((item, idx) => (
                          <li key={idx}>{item}</li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div>
                    <div className="text-[10.5px] font-semibold text-rose-400">
                      Contradicting Evidence
                    </div>
                    {hyp.contradicting_evidence.length === 0 ? (
                      <p className="mt-0.5 text-[11px] text-slate-500">None recorded.</p>
                    ) : (
                      <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-slate-300">
                        {hyp.contradicting_evidence.map((item, idx) => (
                          <li key={idx}>{item}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>

                {hyp.citation_ids.length > 0 && (
                  <div className="mt-2 flex flex-wrap items-center gap-1 border-t border-slate-800/70 pt-1.5">
                    <span className="text-[10px] text-slate-400">Refs:</span>
                    {hyp.citation_ids.map((cid) => (
                      <a
                        key={cid}
                        href={`#citation-${cid}`}
                        onClick={() => setHighlightedCitationId(cid)}
                        className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.2 font-mono text-[10px] text-cyan-300 hover:bg-cyan-500/20"
                      >
                        [{cid}]
                      </a>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>

        {/* 4. Dedicated Unresolved Questions & Partial-Source Warnings Panel (FR-RPT-03, AC-06, NFR-REL-01) */}
        <div
          data-testid="unresolved-questions-panel"
          className="print-avoid-break print-surface rounded-lg border border-amber-500/35 bg-amber-500/10 p-3.5 text-xs"
        >
          <div className="flex items-center gap-2 font-semibold text-amber-200">
            <HelpCircle className="h-4 w-4 text-amber-400" />
            <h3>Unresolved Questions &amp; Required Field Verification (FR-RPT-03)</h3>
          </div>

          {dossier.unresolved_questions.length === 0 ? (
            <p className="mt-1.5 text-slate-300">
              No unresolved telemetry or corroboration gaps flagged for this window.
            </p>
          ) : (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-slate-200">
              {dossier.unresolved_questions.map((q, idx) => (
                <li key={idx} className="font-kannada-safe">
                  {q}
                </li>
              ))}
            </ul>
          )}

          {dossier.tool_warnings && dossier.tool_warnings.length > 0 && (
            <div className="mt-2.5 border-t border-amber-500/25 pt-2">
              <div className="flex items-center gap-1 text-[11px] font-semibold text-amber-300">
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>External Source / Quota Warnings (NFR-REL-01):</span>
              </div>
              <ul className="mt-1 list-disc space-y-0.5 pl-5 text-[11px] text-amber-200/90">
                {dossier.tool_warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          )}
        </div>

        {/* 5. Recommended Reviewing Authority Card (FR-RPT-04, BR-08) */}
        <div
          data-testid="authority-recommendation-card"
          className="print-avoid-break print-surface rounded-lg border border-emerald-500/35 bg-emerald-500/10 p-3.5 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 font-semibold text-emerald-200">
              <Building2 className="h-4 w-4 text-emerald-400" />
              <h3>Recommended Reviewing Authority</h3>
            </div>
            <span className="rounded border border-emerald-500/30 bg-slate-950/70 px-2 py-0.5 font-mono text-[10.5px] text-emerald-300">
              Routing Confidence:{' '}
              {(dossier.authority_recommendation.confidence * 100).toFixed(0)}%
            </span>
          </div>

          <div className="mt-1.5 text-sm font-bold text-slate-100">
            {dossier.authority_recommendation.authority_title ||
              AUTHORITY_META[dossier.authority_recommendation.authority_id]?.title}
          </div>
          <p className="mt-1 text-slate-200">{dossier.authority_recommendation.rationale}</p>

          {dossier.authority_recommendation.recommended_actions.length > 0 && (
            <div className="mt-2.5 border-t border-emerald-500/25 pt-2">
              <div className="text-[11px] font-semibold text-emerald-300">
                Advisory Human-in-the-Loop Next Steps (Zero Autonomous Enforcement):
              </div>
              <ul className="mt-1 list-disc space-y-1 pl-5 text-[11.5px] text-slate-200">
                {dossier.authority_recommendation.recommended_actions.map((act, idx) => (
                  <li key={idx}>{act}</li>
                ))}
              </ul>
            </div>
          )}
        </div>

        {/* 6. Inline Source Citations & Kannada + English Provenance Ledger (FR-CORR-03, FR-UI-05) */}
        <div className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Source Citations &amp; Spatio-Temporal Provenance ({dossier.citations.length})
            </h3>
            <span className="font-mono text-[10px] text-slate-400">
              Kannada + English Titles Preserved (FR-CORR-03)
            </span>
          </div>

          {dossier.citations.length === 0 ? (
            <p className="rounded-lg border border-dashed border-slate-800 p-3 text-xs text-slate-400">
              No external citations recorded (telemetry-only assessment).
            </p>
          ) : (
            <div className="space-y-2">
              {dossier.citations.map((cit) => {
                const isExternal = cit.url.startsWith('http://') || cit.url.startsWith('https://');
                const isHighlighted = highlightedCitationId === cit.citation_id;

                return (
                  <article
                    key={cit.citation_id}
                    id={`citation-${cit.citation_id}`}
                    data-testid={`citation-item-${cit.citation_id}`}
                    className={`print-avoid-break print-surface rounded-lg border p-3 text-xs transition ${
                      isHighlighted
                        ? 'border-cyan-400 bg-cyan-500/15'
                        : 'border-slate-800 bg-slate-950/80'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded bg-cyan-500/20 px-1.5 py-0.5 font-mono text-[10.5px] font-bold text-cyan-300">
                          [{cit.citation_id}]
                        </span>
                        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                          {cit.source_type.replace('_', ' ')}
                        </span>
                        <span
                          className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                            cit.language === 'kn'
                              ? 'border-indigo-500/40 bg-indigo-500/15 text-indigo-200'
                              : 'border-slate-700 bg-slate-900 text-slate-300'
                          }`}
                        >
                          {cit.language === 'kn' ? 'ಕನ್ನಡ (KN)' : cit.language.toUpperCase()}
                        </span>
                      </div>

                      <span className="font-mono text-[10.5px] text-slate-400">
                        {cit.published_at}
                      </span>
                    </div>

                    <div className="mt-1.5">
                      {isExternal ? (
                        <a
                          href={cit.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="print-citation-link font-kannada-safe inline-flex items-center gap-1 font-semibold text-cyan-300 hover:text-cyan-200 hover:underline"
                        >
                          <span>{cit.title}</span>
                          <ExternalLink className="no-print h-3 w-3 shrink-0" />
                        </a>
                      ) : (
                        <span className="font-kannada-safe font-semibold text-slate-100">
                          {cit.title}
                        </span>
                      )}
                    </div>

                    {cit.spatial_relevance && (
                      <div className="mt-1 font-mono text-[10.5px] text-emerald-300">
                        Spatial Alignment: {cit.spatial_relevance}
                      </div>
                    )}

                    <p className="font-kannada-safe mt-1 text-[11.5px] leading-relaxed text-slate-300">
                      {cit.snippet}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </section>
  );
};

export default DossierView;
