declare module 'utif' {
  type IFD = {
    t256?: number[];
    t257?: number[];
    width?: number;
    height?: number;
    [key: string]: unknown;
  };
  const UTIF: {
    decode(buffer: ArrayBuffer): IFD[];
    decodeImage(buffer: ArrayBuffer, image: IFD): void;
    toRGBA8(image: IFD): Uint8Array;
  };
  export default UTIF;
}
