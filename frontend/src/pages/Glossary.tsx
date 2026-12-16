import React, { useEffect, useMemo, useState } from "react";
import { api, Json } from "../api";
import { Card, ErrorBox, Loading } from "../Bits";

export default function Glossary() {
  const [terms, setTerms] = useState<Json[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .get<Json>("/api/glossary")
      .then((d) => setTerms(d.terms))
      .catch((e) => setError(String(e)));
  }, []);

  const filtered = useMemo(() => {
    if (!terms) return [];
    const q = query.toLowerCase().trim();
    if (!q) return terms;
    return terms.filter(
      (t) => t.term.toLowerCase().includes(q) || t.definition.toLowerCase().includes(q)
    );
  }, [terms, query]);

  if (error) return <ErrorBox error={error} />;
  if (!terms) return <Loading />;

  return (
    <div className="grid">
      <Card
        title="Glossary"
        right={<input placeholder="Search terms" value={query} onChange={(e) => setQuery(e.target.value)} />}
      >
        <p className="hint">
          Plain-English definitions for every trading term used in PropDesk.
        </p>
        <dl className="glossary">
          {filtered.map((t) => (
            <div key={t.term}>
              <dt>{t.term}</dt>
              <dd>{t.definition}</dd>
            </div>
          ))}
        </dl>
        {!filtered.length && <p className="muted">No term matches that search.</p>}
      </Card>
    </div>
  );
}
