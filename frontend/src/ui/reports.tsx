"use client";

import { useEffect, useState } from "react";

import { listDocuments, type Result } from "../api/client";
import type { DocumentsResponse } from "../api/schema";
import { isNtsbLink } from "../ntsb";

/** The list of reports. The wake-up state and exact error texts come in steps 4 and 5. */
export function Reports() {
  const [result, setResult] = useState<Result<DocumentsResponse> | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void listDocuments({ signal: controller.signal }).then((r) => {
      if (!controller.signal.aborted) setResult(r);
    });
    return () => controller.abort();
  }, []);

  return (
    <section className="mt-8" aria-labelledby="reports">
      <h2 id="reports" className="text-xl font-semibold">
        The reports
      </h2>
      <div role="status" className="mt-2 text-slate-700">
        {result === null && "Loading the reports…"}
        {result?.ok === false && "The list of reports could not be loaded."}
        {result?.ok === true && `${result.data.documents.length} reports`}
      </div>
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
