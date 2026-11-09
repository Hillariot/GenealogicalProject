import UTIF from 'utif';
// Display-only decoding. The fetched original is never written back or uploaded.
export function tiffPixels(buffer: ArrayBuffer) {
  const images = UTIF.decode(buffer);
  if (images.length !== 1) throw new Error('Нужен одностраничный TIFF.');
  const image = images[0];
  const width = Number(image.t256?.[0]);
  const height = Number(image.t257?.[0]);
  if (
    !Number.isInteger(width) ||
    !Number.isInteger(height) ||
    width < 1 ||
    height < 1 ||
    width > 20000 ||
    height > 20000 ||
    width * height > 25000000
  )
    throw new Error('TIFF превышает лимит просмотра: 25 млн пикселей, сторона до 20000.');
  UTIF.decodeImage(buffer, image);
  const data = UTIF.toRGBA8(image);
  if (data.length !== width * height * 4) throw new Error('Не удалось декодировать TIFF.');
  return { width, height, data };
}
