// Listening for Bluetooth, for knowing which room people are in (backend/providers/ble.py).
//
// Shared by every ESP32 in the house: the bedside display, the girls' room display, the office
// panel and the plain listeners (devices/listener). Each listens to what's being broadcast nearby
// and every few seconds tells the Pi how strongly it heard each one. The Pi compares the rooms
// and works out where everyone is. The devices themselves never show it.
//
// Phones keep changing their Bluetooth address. A phone that's been paired once (with a listener
// built with BLE_ENROLL, in pairing mode: see below) handed over its identity key, and the Pi
// sends every listener the keys; each address heard is checked against them (the Bluetooth
// standard's way: the top half of the address, encrypted with the key, gives the bottom half),
// and a match is reported as "key:<id>". Phones with a beacon app send a fixed iBeacon instead.
//
// It listens passively (asks nothing of anyone) for a third of the time, so the Wi-Fi, which
// shares the radio, carries on as before. Uses NimBLE (lighter than the ESP32's own Bluetooth).
//
//   bleListen::begin();                                   // in setup()
//   bleListen::tick(url, token, "office-panel");          // in loop(): sends a report every 5 s

#pragma once
#include <Arduino.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <NimBLEDevice.h>
#include <WiFi.h>
#include <mbedtls/aes.h>
#ifdef BLE_ENROLL
#include <NimBLEHIDDevice.h>
#include "nimble/nimble/host/services/gap/include/services/gap/ble_svc_gap.h"
#endif

namespace bleListen {

static const uint32_t REPORT_MS = 5000;
#ifndef BLE_SLOTS
#define BLE_SLOTS 40
#endif
static const int SLOTS = BLE_SLOTS;          // different things heard in one report
static const int OTHERS_SENT = 16;    // the strongest things that aren't beacons, for finding watches and earbuds
static const int8_t QUIETEST = -100;  // ignore anything fainter

struct Heard {
  char id[48];    // "ib:<uuid>:<major>:<minor>" for an iBeacon, else "mac:<address>"
  char name[24];  // what it calls itself, if it says
  int32_t sum;
  int16_t n;
  int8_t best;
};

static Heard *heard = nullptr, *copy = nullptr;  // set aside by begin() (the bedside's fixed memory is full)
static int used = 0;
static uint32_t lastReport = 0, dropped = 0, reports = 0;
static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
static bool started = false;
static String lastResult = "not yet";

// --- the paired phones' keys ------------------------------------------------------------------
static const int MAX_KEYS = 8, CACHE = 48;
struct Key {
  char kid[8];
  mbedtls_aes_context aes;
};
static Key keys[MAX_KEYS];
static int nKeys = 0, kv = 0;  // kv: which version of the keys we have (the Pi's number)
struct Known {
  uint8_t addr[6];
  int8_t key;  // which key, or -1: none
};
static Known known[CACHE];  // addresses already checked (a phone keeps one for 15 minutes or so)
static int nKnown = 0, nextKnown = 0;
static SemaphoreHandle_t keyLock = nullptr;
static uint32_t matched = 0;

// Which key a changing ("resolvable private") address belongs to, or -1. Called for each
// broadcast, from Bluetooth's own task.
static int resolve(const uint8_t *a /* least significant byte first */) {
  if (!keyLock || xSemaphoreTake(keyLock, 0) != pdTRUE) return -1;  // the keys are being changed: next time
  int found = -2;
  for (int i = 0; i < nKnown; i++)
    if (!memcmp(known[i].addr, a, 6)) {
      found = known[i].key;
      break;
    }
  if (found == -2) {
    found = -1;
    uint8_t in[16] = {0}, out[16];
    in[13] = a[5];  // the random half, most significant first
    in[14] = a[4];
    in[15] = a[3];
    for (int k = 0; k < nKeys && found < 0; k++) {
      mbedtls_aes_crypt_ecb(&keys[k].aes, MBEDTLS_AES_ENCRYPT, in, out);
      if (out[13] == a[2] && out[14] == a[1] && out[15] == a[0]) found = k;
    }
    memcpy(known[nextKnown].addr, a, 6);
    known[nextKnown].key = found;
    nextKnown = (nextKnown + 1) % CACHE;
    if (nKnown < CACHE) nKnown++;
  }
  xSemaphoreGive(keyLock);
  return found;
}

// The Pi's keys: {"k1": "<32 hex digits, least significant byte first>", ...}.
static void setKeys(JsonObject in, int version) {
  xSemaphoreTake(keyLock, portMAX_DELAY);
  for (int k = 0; k < nKeys; k++) mbedtls_aes_free(&keys[k].aes);
  nKeys = 0;
  for (JsonPair p : in) {
    const char *hex = p.value() | "";
    if (nKeys >= MAX_KEYS || strlen(hex) != 32) continue;
    uint8_t le[16], be[16];
    for (int i = 0; i < 16; i++) {
      char b[3] = {hex[i * 2], hex[i * 2 + 1], 0};
      le[i] = (uint8_t)strtoul(b, nullptr, 16);
    }
    for (int i = 0; i < 16; i++) be[i] = le[15 - i];
    Key &k = keys[nKeys++];
    strlcpy(k.kid, p.key().c_str(), sizeof k.kid);
    mbedtls_aes_init(&k.aes);
    mbedtls_aes_setkey_enc(&k.aes, be, 128);
  }
  nKnown = nextKnown = 0;
  kv = version;
  xSemaphoreGive(keyLock);
}

static bool priority(const char *id) { return !strncmp(id, "ib:", 3) || !strncmp(id, "key:", 4); }

static void note(const char *id, const char *name, int8_t rssi) {
  portENTER_CRITICAL(&lock);
  int i = 0;
  while (i < used && strcmp(heard[i].id, id)) i++;
  if (i == used) {
    if (used == SLOTS) {  // full: replace the faintest non-beacon, if this is stronger
      int weakest = -1;
      for (int k = 0; k < SLOTS; k++)
        if (!priority(heard[k].id) && (weakest < 0 || heard[k].best < heard[weakest].best)) weakest = k;
      if (weakest < 0 || (!priority(id) && heard[weakest].best >= rssi)) {
        dropped++;
        portEXIT_CRITICAL(&lock);
        return;
      }
      i = weakest;
    } else {
      used++;
    }
    strlcpy(heard[i].id, id, sizeof heard[i].id);
    heard[i].name[0] = 0;
    heard[i].sum = 0;
    heard[i].n = 0;
    heard[i].best = QUIETEST;
  }
  Heard &h = heard[i];
  h.sum += rssi;
  if (h.n < 32000) h.n++;
  if (rssi > h.best) h.best = rssi;
  if (name && *name && !h.name[0]) strlcpy(h.name, name, sizeof h.name);
  portEXIT_CRITICAL(&lock);
}

class Listener : public NimBLEAdvertisedDeviceCallbacks {
  void onResult(NimBLEAdvertisedDevice *d) override {
    int rssi = d->getRSSI();
    if (rssi < QUIETEST || rssi >= 0) return;
    char id[48];
    std::string m = d->getManufacturerData();
    if (m.size() == 25 && (uint8_t)m[0] == 0x4C && m[1] == 0 && m[2] == 0x02 && m[3] == 0x15) {
      // An iBeacon: 16 bytes of UUID, then major and minor.
      const uint8_t *u = (const uint8_t *)m.data() + 4;
      snprintf(id, sizeof id, "ib:%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x:%u:%u",
               u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7], u[8], u[9], u[10], u[11], u[12], u[13], u[14], u[15],
               (u[16] << 8) | u[17], (u[18] << 8) | u[19]);
    } else {
      NimBLEAddress addr = d->getAddress();
      const uint8_t *a = addr.getNative();
      int k = addr.getType() == BLE_ADDR_RANDOM && (a[5] & 0xC0) == 0x40 ? resolve(a) : -1;
      if (k >= 0) {
        snprintf(id, sizeof id, "key:%s", keys[k].kid);
        matched++;
      } else {
        snprintf(id, sizeof id, "mac:%s", addr.toString().c_str());
      }
    }
    std::string name = d->haveName() ? d->getName() : "";
    note(id, name.c_str(), (int8_t)rssi);
  }
};

static void begin() {
  heard = (Heard *)calloc(SLOTS, sizeof(Heard));
  copy = (Heard *)calloc(SLOTS, sizeof(Heard));
  keyLock = xSemaphoreCreateMutex();
  if (!heard || !copy || !keyLock) return;
  NimBLEDevice::init("");
  NimBLEScan *scan = NimBLEDevice::getScan();
  scan->setAdvertisedDeviceCallbacks(new Listener(), true);  // true: hear the same thing again and again
  scan->setActiveScan(false);                                // just listen
  scan->setInterval(160);                                    // every 100 ms...
  scan->setWindow(48);                                       // ...listen for 30 ms
  scan->setMaxResults(0);                                    // keep nothing (the callback has it)
  scan->setDuplicateFilter(false);
  started = scan->start(0, nullptr, false);
}

// --- pairing mode: a phone pairs once and hands over its identity key ---------------------------
// Only in a listener built with BLE_ENROLL (the plain listeners and the office panel). It shows up
// in the phone's Bluetooth settings as "Family presence" (a keyboard, which phones pair with
// readily); the phone pairs, the key goes to the Pi, and it lets go. On the phone it can then be
// forgotten: the key stays good unless the phone is reset.
static volatile bool pairing = false, gotKey = false;
static uint32_t pairingUntil = 0;
static char pairIrk[33] = "", pairAddr[18] = "";
static String pairResult = "none yet";

#ifdef BLE_ENROLL

static NimBLEServer *server = nullptr;
static const uint8_t KEYBOARD[] = {0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x85, 0x01, 0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00,
                                   0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01, 0x75, 0x08, 0x81, 0x01, 0x95, 0x06,
                                   0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0};

class Pairing : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer *, ble_gap_conn_desc *desc) override { NimBLEDevice::startSecurity(desc->conn_handle); }
  // NimBLE says "done" before it has saved the phone's keys, so only note it here; the key is read
  // from the saved bond a moment later, in the main loop (readKey).
  void onAuthenticationComplete(ble_gap_conn_desc *desc) override {
    if (!desc->sec_state.encrypted) {
      pairResult = "pairing failed";
      return;
    }
    gotKey = true;
  }
};

static void startPairing() {
  if (pairing) return;
  NimBLEDevice::getScan()->stop();
  if (!server) {
    NimBLEDevice::setSecurityAuth(true, false, true);  // bond (so the phone hands over its key), no PIN
    NimBLEDevice::setSecurityIOCap(BLE_HS_IO_NO_INPUT_OUTPUT);
    NimBLEDevice::setSecurityInitKey(BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID);
    NimBLEDevice::setSecurityRespKey(BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID);
    ble_svc_gap_device_name_set("Family presence");
    server = NimBLEDevice::createServer();
    server->setCallbacks(new Pairing());
    server->advertiseOnDisconnect(false);  // NimBLE would advertise again after each phone: pairing mode only
    NimBLEHIDDevice *hid = new NimBLEHIDDevice(server);
    hid->manufacturer("Family dashboard");
    hid->pnp(0x02, 0xe502, 0xa111, 0x0210);
    hid->hidInfo(0x00, 0x01);
    hid->reportMap((uint8_t *)KEYBOARD, sizeof KEYBOARD);
    hid->inputReport(1);
    hid->startServices();
    NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
    adv->setAppearance(0x03C1);  // a keyboard
    adv->addServiceUUID(hid->hidService()->getUUID());
    adv->setName("Family presence");
    adv->setScanResponse(true);
  }
  gotKey = false;
  pairing = true;
  pairingUntil = millis() + 180000;
  pairResult = "waiting";
  NimBLEDevice::startAdvertising();
}

static void stopPairing() {
  if (server)
    for (uint16_t h : server->getPeerDevices()) server->disconnect(h);
  NimBLEDevice::stopAdvertising();
  NimBLEDevice::deleteAllBonds();  // the Pi has the key; nothing to keep here
  pairing = false;
}

static void pairingTick() {
  if (pairing && !gotKey && (int32_t)(millis() - pairingUntil) > 0) {
    pairResult = "timed out";
    stopPairing();
  }
}

// The bond just saved (the only one: they're all deleted after each pairing) has the phone's
// identity key and its real address.
static void readKey() {
  strlcpy(pairIrk, "", sizeof pairIrk);
  strlcpy(pairAddr, "", sizeof pairAddr);
  ble_addr_t peers[4];
  int n = 0;
  for (int tries = 0; tries < 10 && !n; tries++) {
    if (ble_store_util_bonded_peers(peers, &n, 4) || !n) delay(100);
  }
  for (int i = n - 1; i >= 0; i--) {
    struct ble_store_key_sec key = {};
    struct ble_store_value_sec value = {};
    key.peer_addr = peers[i];
    if (ble_store_read_peer_sec(&key, &value) || !value.irk_present) continue;
    for (int j = 0; j < 16; j++) sprintf(pairIrk + j * 2, "%02x", value.irk[j]);
    const uint8_t *a = peers[i].val;
    snprintf(pairAddr, sizeof pairAddr, "%02x:%02x:%02x:%02x:%02x:%02x", a[5], a[4], a[3], a[2], a[1], a[0]);
    return;
  }
  pairResult = n ? "paired, but no key" : "paired, but nothing saved";
}

static void sendPairing(const char *url, const char *token, const char *receiver) {
  if (!gotKey) return;
  gotKey = false;
  delay(300);  // let NimBLE save the bond
  readKey();
  String body = String("{\"receiver\":\"") + receiver + "\",\"irk\":\"" + pairIrk + "\",\"addr\":\"" + pairAddr + "\"}";
  HTTPClient http;
  http.setTimeout(5000);
  http.begin(String(url) + "/api/ble/enrolled");
  http.addHeader("Authorization", String("Bearer ") + token);
  http.addHeader("Content-Type", "application/json");
  int code = http.POST(body);
  http.end();
  pairResult = String(*pairIrk ? "key sent to the Pi: " : "no key: ") + code;
  delay(500);  // let the phone finish before letting go
  stopPairing();
}
#else
static void startPairing() {}
static void pairingTick() {}
static void sendPairing(const char *, const char *, const char *) {}
#endif

// Keeps the scan going (it can stop after a Wi-Fi hiccup) and sends a report every REPORT_MS.
static void tick(const char *url, const char *token, const char *receiver) {
  if (!started) return;
  NimBLEScan *scan = NimBLEDevice::getScan();
  pairingTick();
  if (!pairing && !scan->isScanning()) scan->start(0, nullptr, false);
  uint32_t now = millis();
  if (now - lastReport < REPORT_MS || WiFi.status() != WL_CONNECTED) return;
  lastReport = now;

  portENTER_CRITICAL(&lock);
  int n = used;
  memcpy(copy, heard, sizeof(Heard) * n);
  used = 0;
  portEXIT_CRITICAL(&lock);

  // Beacons always; of the rest, the strongest few.
  bool sent[SLOTS] = {false};
  String body;
  body.reserve(2400);
  body += "{\"receiver\":\"";
  body += receiver;
  body += "\",\"mac\":\"" + WiFi.macAddress() + "\",\"ip\":\"" + WiFi.localIP().toString() + "\",\"rssi\":" + WiFi.RSSI();
  body += ",\"up\":" + String(now / 1000) + ",\"heap\":" + String(ESP.getFreeHeap()) + ",\"dropped\":" + String(dropped) + ",\"kv\":" + String(kv) + ",\"seen\":[";
  bool first = true;
  auto add = [&](const Heard &h) {
    if (!first) body += ",";
    first = false;
    body += "{\"id\":\"";
    body += h.id;
    body += "\",\"rssi\":" + String((int)lroundf((float)h.sum / h.n)) + ",\"best\":" + String(h.best) + ",\"n\":" + String(h.n);
    if (h.name[0]) {
      body += ",\"name\":\"";
      for (const char *c = h.name; *c; c++)
        if (*c >= 32 && *c < 127 && *c != '"' && *c != '\\') body += *c;
      body += "\"";
    }
    body += "}";
  };
  for (int i = 0; i < n; i++)
    if (priority(copy[i].id)) {
      add(copy[i]);
      sent[i] = true;
    }
  for (int k = 0; k < OTHERS_SENT; k++) {
    int best = -1;
    for (int i = 0; i < n; i++)
      if (!sent[i] && (best < 0 || copy[i].best > copy[best].best)) best = i;
    if (best < 0) break;
    add(copy[best]);
    sent[best] = true;
  }
  body += "]}";

  HTTPClient http;
  http.setTimeout(3000);
  http.begin(String(url) + "/api/ble/report");
  http.addHeader("Authorization", String("Bearer ") + token);
  http.addHeader("Content-Type", "application/json");
  int code = http.POST(body);
  // Back: the keys when ours are out of date, and whether to go into pairing mode.
  if (code == 200) {
    JsonDocument reply;
    if (!deserializeJson(reply, http.getString())) {
      if (reply["keys"].is<JsonObject>()) setKeys(reply["keys"].as<JsonObject>(), reply["kv"] | 0);
      if (reply["enroll"] | false) startPairing();
    }
  }
  http.end();
  reports++;
  lastResult = String(code) + ", " + n + " heard";
  sendPairing(url, token, receiver);
}

static String info() {
  return String("bluetooth: ") + (started ? "listening" : "off") + ", " + reports + " reports, last: " + lastResult + "\nkeys: " + nKeys +
         " (version " + kv + "), " + matched + " matches\npairing: " + (pairing ? "on" : "off") + ", last: " + pairResult + "\n";
}

}  // namespace bleListen
