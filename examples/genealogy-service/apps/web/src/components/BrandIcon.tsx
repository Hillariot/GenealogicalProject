export function BrandIcon() {
  return (
    <img
      className="brand-icon"
      src={import.meta.env.BASE_URL + 'istoki.svg'}
      alt=""
      width={36}
      height={36}
      aria-hidden="true"
      draggable={false}
    />
  );
}
