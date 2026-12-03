export function DelayValue({ seconds }: { seconds: number | null }) {
  if (seconds === null)
    return (
      <span aria-label="Delay unavailable" className="delay-unknown">
        —
      </span>
    )
  const minutes = (seconds / 60).toFixed(1)
  return (
    <span
      aria-label={`${minutes} minutes observed delay`}
      className="delay-value"
    >
      {minutes} min
    </span>
  )
}
