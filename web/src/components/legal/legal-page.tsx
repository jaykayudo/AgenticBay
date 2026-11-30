/** A plain legal page; the final wording comes from counsel (Phase 13 keeps placeholders). */
export function LegalPage({
  title,
  intro,
  sections,
}: {
  title: string;
  intro: string;
  sections: { heading: string; body: string }[];
}) {
  return (
    <article className="mx-auto max-w-3xl px-4 py-16 sm:px-6">
      <p className="text-sm font-semibold text-primary">Legal</p>
      <h1 className="mt-2 font-display text-4xl font-bold tracking-tight sm:text-5xl">{title}</h1>
      <p className="mt-4 text-lg text-muted-foreground">{intro}</p>
      <p className="mt-6 rounded-xl border border-status-warning/30 bg-status-warning/8 px-4 py-3 text-sm">
        Draft for review: this text is a placeholder and is not yet the binding version.
      </p>
      <div className="mt-10 space-y-8">
        {sections.map((s) => (
          <section key={s.heading}>
            <h2 className="font-display text-2xl font-semibold">{s.heading}</h2>
            <p className="mt-2 leading-7 text-muted-foreground">{s.body}</p>
          </section>
        ))}
      </div>
    </article>
  );
}
