import type { API } from 'homebridge';
import { PLATFORM, PLUGIN, ZephyrPlatform } from './platform.js';

export default function register(api: API): void {
  api.registerPlatform(PLUGIN, PLATFORM, ZephyrPlatform);
}
