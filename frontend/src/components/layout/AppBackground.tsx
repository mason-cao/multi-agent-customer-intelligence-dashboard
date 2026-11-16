/** Ambient orbs and vignette drawn behind every full-screen view. */
export default function AppBackground() {
  return (
    <>
      <div className="bg-orbs" aria-hidden="true">
        {[1, 2, 3, 4, 5, 6].map((n) => (
          <div key={n} className={`bg-orb bg-orb--${n}`} />
        ))}
      </div>
      <div className="bg-vignette" aria-hidden="true" />
    </>
  );
}
