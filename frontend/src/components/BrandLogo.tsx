interface BrandLogoProps {
  size?: number
  showVersion?: boolean
  onClick?: () => void
}

export function BrandLogo({ size = 28, showVersion = false, onClick }: BrandLogoProps) {
  return (
    <div
      onClick={onClick}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 9,
        cursor: onClick ? 'pointer' : 'default',
        userSelect: 'none',
        flexShrink: 0,
      }}
    >
      <img src="/manta.svg" width={size + 8} height={size + 8} alt="" />
      <span style={{ fontWeight: 800, fontSize: size >= 24 ? 20 : 17, letterSpacing: '-0.045em', color: '#082239' }}>
        Fork<span style={{ color: '#00796f' }}>Manta</span>
      </span>
      {showVersion && (
        <span className="mono" style={{ fontSize: 12, color: '#64748b', fontWeight: 600 }}>
          v1.0.0
        </span>
      )}
    </div>
  )
}
