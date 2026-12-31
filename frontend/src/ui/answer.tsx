import type { AskResponse, CitationOut, DocumentOut } from "../api/schema";
import { isNtsbLink } from "../ntsb";

type Props = { response: AskResponse; documents: DocumentOut[] };

/** Every text goes to React as a plain string, so HTML and Markdown stay visible as typed. */
export function Answer({ response, documents }: Props) {
  const citations = new Map(response.citations.map((c) => [c.n, c]));
  return (
    <ol className="mt-4 space-y-6">
      {response.claims.map((claim, i) => (
        <li key={i}>
          <p className="text-lg">{claim.text}</p>
          {claim.citations.map((n) => {
            const citation = citations.get(n);
            return citation && <Source key={n} citation={citation} documents={documents} />;
          })}
        </li>
      ))}
    </ol>
  );
}

function Source({ citation, documents }: { citation: CitationOut; documents: DocumentOut[] }) {
  // The link comes from the list of reports, never from the answer.
  const url = documents.find((d) => d.id === citation.document_id)?.ntsb_url;
  const place = [
    citation.accident_number,
    citation.section && `section “${citation.section}”`,
    `page ${citation.page}`,
  ];
  return (
    <figure className="mt-2 border-l-4 border-slate-400 pl-4">
      <blockquote className="whitespace-pre-wrap break-words">{citation.quote}</blockquote>
      {citation.quote_truncated && (
        <p className="text-sm text-slate-600">The quote is longer in the report.</p>
      )}
      <figcaption className="mt-1 break-words text-sm text-slate-600">
        <cite className="font-semibold not-italic">{citation.title}</cite>
        <br />
        {place.filter(Boolean).join(", ")}
        {url !== undefined && isNtsbLink(url) && (
          <>
            {" · "}
            <a href={url} target="_blank" rel="noopener noreferrer" className="text-blue-700 underline">
              Open the NTSB report<span className="sr-only"> {citation.accident_number} (new tab)</span>
            </a>
          </>
        )}
      </figcaption>
    </figure>
  );
}
