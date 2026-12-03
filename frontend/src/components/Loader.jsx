// What waiting looks like everywhere. A plain "Loading…" that sits for three
// seconds reads as a page that has stopped; motion reads as work in progress.
//
// <Loader />            centred dots and a label, for a page or a section
// <Loader compact />    the same with less room around it, for a panel
// <Skeleton />          the shape of the page about to arrive, shimmering
// <Skeleton cards />    a grid of card shapes, for a list of cards

export default function Loader({ label = 'Loading', compact = false }) {
  return (
    <div className={'loader' + (compact ? ' loader--compact' : '')} role="status" aria-live="polite">
      <span className="loader-dots" aria-hidden="true"><i /><i /><i /></span>
      {label && <span className="loader-label">{label}</span>}
    </div>
  )
}

export function Skeleton({ cards = false, count = 3 }) {
  if (cards) {
    return (
      <div className="skel-grid" role="status" aria-label="Loading">
        {Array.from({ length: count }, (_, i) => (
          <div className="skel-card" key={i}>
            <div className="skel-row"><span className="skel skel--pill" /><span className="skel skel--pill" /></div>
            <span className="skel skel--title" />
            <span className="skel skel--line" />
            <span className="skel skel--line skel--short" />
            <div className="skel-row skel-row--fill"><span className="skel skel--box" /><span className="skel skel--box" /><span className="skel skel--box" /></div>
          </div>
        ))}
      </div>
    )
  }
  return (
    <div className="skel-page" role="status" aria-label="Loading">
      <span className="skel skel--heading" />
      <span className="skel skel--line skel--short" />
      <div className="skel-row skel-row--fill">
        <span className="skel skel--tile" /><span className="skel skel--tile" /><span className="skel skel--tile" />
      </div>
      <span className="skel skel--panel" />
      <span className="skel skel--panel skel--panel-short" />
    </div>
  )
}
