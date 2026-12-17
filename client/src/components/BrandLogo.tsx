import { BRAND } from "../lib/brand";

export default function BrandLogo({ className, alt = "", draggable = false }: {
  className?: string;
  alt?: string;
  draggable?: boolean;
}) {
  return (
    <span className="brand-logo">
      <img src={BRAND.logo} alt={alt} className={className} draggable={draggable} />
    </span>
  );
}
