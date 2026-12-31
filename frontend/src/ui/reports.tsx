import type { Result } from "../api/client";
import type { DocumentsResponse } from "../api/schema";
import { isNtsbLink } from "../ntsb";

/** The list of reports. null: not loaded yet. */
export function Reports({ result }: { result: Result<DocumentsResponse> | null }) {
  return (
    <section className="mt-12" aria-labelledby="reports">
      <h2 id="reports" className="text-xl font-semibold">
        The reports
      </h2>
      {result === null && <p className="mt-2 text-slate-700">The list appears when the backend is ready.</p>}
      {result?.ok === false && (
        <p className="mt-2 text-slate-700">
          The list of reports could not be loaded, so answers have no links to the NTSB.
        </p>
      )}
      {result?.ok === true && (
        <ul className="mt-3 space-y-2">
          {result.data.documents.map((report) => (
            <li key={report.id}>
              {isNtsbLink(report.ntsb_url) ? (
                <a
                  href={report.ntsb_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-blue-700 underline"
                >
                  {report.title}
                </a>
              ) : (
                report.title
              )}{" "}
              <span className="text-sm text-slate-600">{report.accident_number}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
