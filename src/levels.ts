/** Convert discrete hardware levels to and from HomeKit's percentage scale. */
export function percent(level: number, maximum: number | null): number {
  if (
    maximum === null ||
    !Number.isInteger(maximum) ||
    maximum <= 0 ||
    !Number.isInteger(level) ||
    level < 0 ||
    level > maximum
  ) {
    throw new Error('Unknown hood level');
  }
  return Math.round((100 * level) / maximum);
}

export function discrete(value: unknown, maximum: number | null): number {
  if (
    typeof value !== 'number' ||
    !Number.isFinite(value) ||
    value < 0 ||
    value > 100 ||
    maximum === null ||
    !Number.isInteger(maximum) ||
    maximum <= 0
  ) {
    throw new Error('Invalid hood level');
  }
  return value === 0 ? 0 : Math.max(1, Math.round((value * maximum) / 100));
}
