type HermesLogoProps = {
  className?: string;
};

const HermesLogo = ({ className = 'w-5 h-5' }: HermesLogoProps) => {
  return (
    <img
      src={`${import.meta.env.BASE_URL}icons/hermes.png`}
      alt="Hermes"
      className={className}
    />
  );
};

export default HermesLogo;
