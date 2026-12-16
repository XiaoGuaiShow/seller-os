import { BRAND } from "../../../lib/brand";

export default function IvyeaLogo({ className = "w-5 h-5" }: { className?: string }) {
  return <img src={BRAND.logo} alt={BRAND.agentName} className={className} />;
}
