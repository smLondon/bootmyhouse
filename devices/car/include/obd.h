// The car itself: an OBD adapter (ELM327-type, over Bluetooth LE: a Veepeak OBDCheck BLE) in the
// car's diagnostic port, read by src/obd.cpp in a task of its own, and each trip added up and kept
// in flash until the Pi has it. See src/obd.cpp for how.
#pragma once
#include <Arduino.h>

// What the car says now. NAN: not known (not read yet, or the car doesn't give it).
struct ObdNow {
  bool linked;          // the adapter's connected and answering
  bool carAwake;        // ...and the car's answering it (ignition on)
  bool engine;          // the engine's running (revs over 300 in the last few seconds)
  bool sim;             // practice mode: made-up driving, for trying the screens at home
  char status[40];      // in words: "Looking for the adapter", "Talking to the car"...
  float kmh, rpm, coolant, fuelPct, volts, boostBar, ambient, intake, load, oilTemp;
  float fuelRateLh;     // litres an hour (only from the engine's own figure, or a petrol's airflow)
  bool mil;             // the engine light
  uint8_t codeCount;    // fault codes, from every control unit that answers (see Fault)
  struct Fault {
    char code[10];      // "P0401" (the engine's standard list) or "C1A00-64" (a control unit's own, with its fault type)
    uint16_t module;    // the control unit's CAN address (0x760...); 0: the standard engine list (modes 03/07/0A)
    uint8_t kind;       // FAULT_STORED | FAULT_PENDING | FAULT_PERMANENT | FAULT_NOW
  } codes[24];
  uint8_t moduleCount;  // the control units found on the car's network (each one's codes read in turn)
  uint16_t modules[24];
  char moduleNames[24][20];  // what each says it is (UDS F197 or its part number), "" if it won't say
  bool faultsFull;      // every control unit has been read at least once since the car woke
  char vin[18];         // "" if the car won't say (many older cars)
  char sig[9];          // the car's signature (its protocol and the readings it has): tells cars apart without a VIN
  char protocol[24];
  char adapter[24];     // its Bluetooth name
  uint32_t answers, misses;
  unsigned long seenAt; // millis() of the car's last answer
};

// The trip so far (while one's going on).
struct TripNow {
  bool active;
  unsigned long startMs;
  uint32_t secs;
  float km, fuelL;      // fuelL: NAN when the car gives no way to tell
};

enum { FAULT_STORED = 1, FAULT_PENDING = 2, FAULT_PERMANENT = 4, FAULT_NOW = 8 };

extern ObdNow obd;
extern TripNow trip;

void obdSetup();               // starts the task (and checks the flash for a trip cut off by the power)
void obdSim(bool on);          // practice mode on or off
void obdForgetAdapter();       // a new adapter: the next one in sight is used (and remembered)
void obdScan();
void obdSetFuel(bool petrol);  // the car's fuel, as the Pi knows it (older cars don't say)                // look for the car's control units again (at the next stop)
String obdLiveJson();          // how things are now, for the Pi
String obdStatusJson();        // everything it knows, for /obd (debugging at home)
String obdCommand(const String &cmd, unsigned long waitMs);  // send the adapter a command (debugging)

// The fault codes that matter while driving: failing now, or in the engine's standard list.
int faultsNow();
int faultNowAt(int k);  // the k-th of them, as an index into obd.codes; -1 if none

// Finished trips waiting for the Pi, oldest first.
int tripsQueued();
bool tripNext(String &path, String &json, String &id);  // the next one to send
void tripDone(const String &path);                      // the Pi has it: forget it
void memNote(const char *when);  // free memory to the USB log (main.cpp)
extern volatile bool netBusy;   // main.cpp: talking to the Pi just now (no Bluetooth search meanwhile)
extern volatile bool updating;  // main.cpp: a firmware update over Wi-Fi is under way
void obdCopy(ObdNow &to);       // a copy of the car's values just now (for one frame of the gauges)
