import { isAbsolute } from 'node:path';
import type {
  API,
  Characteristic,
  CharacteristicValue,
  DynamicPlatformPlugin,
  HapStatusError,
  Logging,
  PlatformAccessory,
  PlatformConfig,
  Service,
  WithUUID,
} from 'homebridge';
import { discrete, percent } from './levels.js';
import { ManagedWorker, managedRuntime, socketFor } from './managed.js';
import { confirms, freshOnline, rpc } from './protocol.js';
import type { Result, Snapshot, WriteOperation } from './protocol.js';

export const PLUGIN = 'homebridge-zephyr-connect';
export const PLATFORM = 'ZephyrConnect';
const POLL_INTERVAL_MS = 10_000;
const DELAY_PRESET_SECONDS = 300;
type ServiceType = WithUUID<typeof Service>;
type CharacteristicType = WithUUID<new () => Characteristic>;
type Getter = () => CharacteristicValue;
type Setter = (value: CharacteristicValue) => Promise<void>;

export class ZephyrPlatform implements DynamicPlatformPlugin {
  private readonly Service;
  private readonly C;
  private readonly uuid: string;
  private readonly enabled: boolean;
  private readonly controlAllowed: boolean;
  private readonly name: string;
  private readonly socketPath?: string;
  private readonly managed?: ManagedWorker;
  private readonly bindings = new Map<Characteristic, Getter>();
  private accessory?: PlatformAccessory;
  private snapshot?: Snapshot;
  private available = false;
  private controlEnabled = false;
  private needsRead = false;
  private refreshing = false;
  private commanding = false;
  private revision = 0;
  private stopped = false;
  private timer?: NodeJS.Timeout;
  private lastFan = 1;
  private lastLight = 1;
  private model?: string;
  private servicesChanged = false;

  constructor(
    private readonly log: Logging,
    config: PlatformConfig,
    private readonly api: API,
  ) {
    this.Service = api.hap.Service;
    this.C = api.hap.Characteristic;
    this.uuid = api.hap.uuid.generate('olearygood:zephyr-connect:single-hood');
    this.enabled = config.enabled === true;
    this.controlAllowed =
      typeof config.socketPath === 'string' && !!config.socketPath
        ? config.allowControl !== false
        : config.allowControl === true;
    this.name = typeof config.name === 'string' && config.name.trim() ? config.name : 'Range hood';
    const socketPath: unknown = config.socketPath;
    if (typeof socketPath === 'string' && socketPath) {
      if (isAbsolute(socketPath)) this.socketPath = socketPath;
    } else {
      try {
        const runtime = managedRuntime(api.user.storagePath());
        this.socketPath = socketFor(runtime);
        this.managed = new ManagedWorker(
          runtime,
          config.allowControl === true,
          typeof config.controlRevision === 'string' ? config.controlRevision : undefined,
          (code) => {
            this.log.info(
              `Zephyr connection: ${code}. Open plugin settings to manage the account.`,
            );
          },
        );
      } catch {
        this.log.warn('Zephyr cannot access its private connection storage. Open plugin settings.');
      }
    }

    api.on('didFinishLaunching', () => {
      if (!this.enabled) return;
      if (!this.socketPath) {
        this.log.warn('Zephyr connection needs attention. Open plugin settings.');
        return;
      }
      this.managed?.start();
      void this.refresh();
      this.timer = setInterval(() => void this.refresh(), POLL_INTERVAL_MS);
      this.timer.unref();
    });
    api.on('shutdown', () => {
      this.stopped = true;
      clearInterval(this.timer);
      this.managed?.stop();
    });
  }

  configureAccessory(accessory: PlatformAccessory): void {
    if (accessory.UUID !== this.uuid) return;
    this.accessory = accessory;
    // Bind cached services before the first refresh so getters never serve stale values.
    this.wireServices();
    this.publish();
  }

  private failure(): HapStatusError {
    return new this.api.hap.HapStatusError(this.api.hap.HAPStatus.SERVICE_COMMUNICATION_FAILURE);
  }

  private current(): Snapshot {
    if (!this.enabled || !this.available || !this.snapshot || !freshOnline(this.snapshot)) {
      throw this.failure();
    }
    return this.snapshot;
  }

  private value<K extends keyof Snapshot['state']>(key: K): NonNullable<Snapshot['state'][K]> {
    const value = this.current().state[key];
    if (value === null || value === undefined) throw this.failure();
    return value;
  }

  private accept(result: Result): void {
    const wasBlocked = this.needsRead;
    this.controlEnabled = this.controlAllowed && result.control_enabled;
    this.needsRead = result.needs_read;
    if (this.needsRead && !wasBlocked) {
      this.log.warn(
        'Zephyr needs an explicit fresh read after an uncertain command. Open Zephyr plugin settings to review the hood.',
      );
    }
    const snapshot = result.snapshot;
    if (!result.ok || !result.available || !snapshot || !freshOnline(snapshot))
      throw this.failure();
    const wasAvailable = this.available;
    this.snapshot = snapshot;
    this.available = true;
    if (snapshot.state.fan_speed !== null && snapshot.state.fan_speed > 0)
      this.lastFan = snapshot.state.fan_speed;
    if (snapshot.state.light_level !== null && snapshot.state.light_level > 0)
      this.lastLight = snapshot.state.light_level;

    const freshAccessory = !this.accessory;
    const accessory = this.accessory ?? new this.api.platformAccessory(this.name, this.uuid);
    this.accessory = accessory;
    this.servicesChanged = false;
    if (freshAccessory || this.model !== snapshot.model) {
      accessory
        .getService(this.Service.AccessoryInformation)
        ?.setCharacteristic(this.C.Manufacturer, 'Zephyr')
        .setCharacteristic(this.C.Model, snapshot.model)
        .setCharacteristic(this.C.SerialNumber, 'Zephyr Connect');
      this.model = snapshot.model;
      this.servicesChanged = true;
    }
    this.wireServices();
    this.publish();
    if (freshAccessory) {
      this.api.registerPlatformAccessories(PLUGIN, PLATFORM, [accessory]);
    } else if (this.servicesChanged) {
      this.api.updatePlatformAccessories([accessory]);
    }
    if (!wasAvailable) this.log.info('Zephyr hood state is available.');
  }

  private unavailable(): void {
    if (this.available) this.log.warn('Zephyr hood state is unavailable.');
    this.available = false;
    this.publish();
  }

  async refresh(): Promise<void> {
    if (!this.enabled || !this.socketPath || this.refreshing || this.commanding || this.stopped)
      return;
    this.refreshing = true;
    const revision = this.revision;
    try {
      const result = await rpc(this.socketPath, { op: 'status' });
      if (result.outcome !== 'status') throw this.failure();
      if (revision === this.revision && !this.stopped) this.accept(result);
    } catch {
      if (revision === this.revision && !this.stopped) this.unavailable();
    } finally {
      this.refreshing = false;
    }
  }

  private async send(operation: WriteOperation, value: number): Promise<void> {
    this.current();
    if (
      !this.socketPath ||
      !this.controlEnabled ||
      this.needsRead ||
      this.commanding ||
      this.stopped
    ) {
      throw this.failure();
    }
    this.commanding = true;
    this.revision += 1;
    let result: Result | undefined;
    try {
      result = await rpc(this.socketPath, { op: operation, value, confirm: true });
      if (
        !result.confirmed ||
        !confirms(result.snapshot, operation, value) ||
        (result.outcome !== 'confirmed' && result.outcome !== 'unchanged')
      ) {
        this.needsRead ||= result.needs_read || result.outcome === 'uncertain';
        if (this.needsRead)
          this.log.warn(
            'Zephyr command outcome needs a fresh read. Open Zephyr plugin settings to review the hood.',
          );
        throw this.failure();
      }
      if (!this.stopped) this.accept(result);
    } catch {
      if (!result) {
        this.needsRead = true;
        this.log.warn(
          'Zephyr command reply was lost. Request a fresh read before another command.',
        );
      }
      this.unavailable();
      throw this.failure();
    } finally {
      this.commanding = false;
    }
  }

  private service(
    type: ServiceType,
    name: string,
    subtype: string,
    supported: boolean,
  ): Service | undefined {
    const accessory = this.accessory;
    if (!accessory) return undefined;
    const existing = accessory.getServiceById(type, subtype);
    if (existing) return existing;
    if (!supported) return undefined;
    this.servicesChanged = true;
    return accessory.addService(new type(name, subtype));
  }

  private bind(
    service: Service,
    characteristic: CharacteristicType,
    getter: Getter,
    setter?: Setter,
  ): void {
    const instance = service.getCharacteristic(characteristic);
    if (this.bindings.has(instance)) return;
    instance.onGet(getter);
    if (setter) instance.onSet(setter);
    this.bindings.set(instance, getter);
  }

  private maximum(kind: 'fan' | 'light'): number {
    const caps = this.current().capabilities;
    const max = kind === 'fan' ? caps.max_fan_speed : caps.max_light_level;
    if (max === null || max <= 0) throw this.failure();
    return max;
  }

  private wireServices(): void {
    const caps = this.snapshot?.capabilities;
    const state = this.snapshot?.state;
    const fan = this.service(
      this.Service.Fanv2,
      'Zephyr Fan',
      'fan',
      (caps?.max_fan_speed ?? 0) > 0,
    );
    if (fan) {
      this.bind(
        fan,
        this.C.Active,
        () => (this.value('fan_speed') > 0 ? this.C.Active.ACTIVE : this.C.Active.INACTIVE),
        async (active) => {
          if (active !== this.C.Active.ACTIVE && active !== this.C.Active.INACTIVE)
            throw this.failure();
          await this.send(
            'fan',
            active === this.C.Active.ACTIVE ? Math.min(this.lastFan, this.maximum('fan')) : 0,
          );
        },
      );
      this.bind(
        fan,
        this.C.RotationSpeed,
        () => percent(this.value('fan_speed'), this.maximum('fan')),
        (value) => this.send('fan', discrete(value, this.maximum('fan'))),
      );
    }
    const light = this.service(
      this.Service.Lightbulb,
      'Zephyr Cooktop Light',
      'light',
      (caps?.max_light_level ?? 0) > 0,
    );
    if (light) {
      this.bind(
        light,
        this.C.On,
        () => this.value('light_level') > 0,
        async (on) => {
          if (typeof on !== 'boolean') throw this.failure();
          await this.send('light', on ? Math.min(this.lastLight, this.maximum('light')) : 0);
        },
      );
      this.bind(
        light,
        this.C.Brightness,
        () => percent(this.value('light_level'), this.maximum('light')),
        (value) => this.send('light', discrete(value, this.maximum('light'))),
      );
    }
    const delay = this.service(
      this.Service.Switch,
      'Zephyr Delay Off 5 min',
      'delay',
      state?.delay_set_s != null && state.delay_remaining_s != null,
    );
    if (delay) {
      this.bind(
        delay,
        this.C.On,
        () => this.value('delay_remaining_s') > 0,
        async (on) => {
          if (typeof on !== 'boolean') throw this.failure();
          await this.send('delay', on ? DELAY_PRESET_SECONDS : 0);
        },
      );
    }
    this.wireFilter('grease', 'Grease Filter', (caps?.max_grease_filter_hours ?? 0) > 0);
    this.wireFilter(
      'charcoal',
      'Charcoal Filter',
      (caps?.max_charcoal_filter_hours ?? 0) > 0 && state?.recirculating === true,
    );
  }

  private wireFilter(kind: 'grease' | 'charcoal', name: string, supported: boolean): void {
    const service = this.service(this.Service.FilterMaintenance, name, kind, supported);
    if (!service) return;
    const life = () => {
      if (kind === 'charcoal' && this.value('recirculating') !== true) throw this.failure();
      return this.value(kind === 'grease' ? 'grease_life_pct' : 'charcoal_life_pct');
    };
    this.bind(service, this.C.FilterLifeLevel, () => Math.round(life()));
    this.bind(service, this.C.FilterChangeIndication, () =>
      life() <= 15
        ? this.C.FilterChangeIndication.CHANGE_FILTER
        : this.C.FilterChangeIndication.FILTER_OK,
    );
  }

  private publish(): void {
    for (const [characteristic, getter] of this.bindings) {
      try {
        characteristic.updateValue(getter());
      } catch {
        characteristic.updateValue(this.failure());
      }
    }
  }
}
