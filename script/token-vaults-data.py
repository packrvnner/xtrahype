#!/usr/bin/env python3
"""Builds what is needed to open the token vaults on Elysium (November 2026): one vault each for MONTRA, LiquidV,
e/acc, ICE, NUM, QUOTED, TOKOS, SYMB, JELLY, BLOB, VOLTA and NEST.

BLOB: three different coins on Elysium use that name. The vault is for the most traded one, 0x547A...aaaC, whose
main pool is against KNTQ.

A vault for ELO was looked at too and is not here:
  ELO   cannot have a vault. The coin itself refuses to be paid out of the pool manager for any pool but its own
        (a transfer from the pool manager reverts with UnauthorizedPoolManagerTransfer unless its pool's hook has
        allowed it), so in any other pool tokens could go in and never come out. Found on a fork, 2026-11-28.

Every one of these coins has its main pool behind a hook (a launchpad's, or the project's own), and the vault
contract takes hookless pools only. So each vault sits in a hookless pool beside the main one:

  join   nine coins have a hookless pool that other people provide liquidity in, that traders are sent through and
         that sits at the coin's market price. The vault joins the one with the most liquidity and trading on
         2026-11-28. One transaction: the vault itself.
  new    e/acc, VOLTA and NEST have no hookless pool worth joining (e/acc's one holds buy orders only and sits a
         third under the market; VOLTA's holds $9; NEST has none). The vault gets a pool of its own (native HYPE
         and the coin, 1%, spacing 200; 0.9%, spacing 90 for VOLTA, whose 1% pool is the $9 one), where it is the
         only liquidity to begin with, as the wANTx and wNVDAx vaults are. Two transactions: the pool, put at the
         main pool's price of that moment through the live EmptyPoolPrice helper (which opens it, or moves it if
         somebody opened that pool before and left it empty), then the vault.

The vault is the same contract everywhere (LiquidityVaultV2, frozen source), created through the standard CREATE2
factory, so every address is known beforehand and every vault's data is fixed and written here. Fee recipient:
VaultFeeSplit (20% of the vault's cut to the creator wallet, 80% to the vault fee inbox), owner and keeper as the
other vaults. Ranges: about 6,000 ticks either side (a little under half down, about 80% up), as the coin vaults.
Caps: about $10,000 of value each to start with (counted in the pool's second token, so fixed here as amounts).

`ref` is how the bot and the pages check a vault's pool against the coin's main market: a list of pools whose
ticks, added with the signs given, give the tick the vault's pool should be near.

  python3 script/token-vaults-data.py             writes site/tools/token-vaults-data.json and the deployment record
  python3 script/token-vaults-data.py --local     the same for a local fork of Elysium (port 8621, or --port N)
  python3 script/token-vaults-data.py --verify    replays every step on a FRESH fork on that port, reads everything
                                                  back, records the gas, then deposits, compounds, moves the range
                                                  as the bot would and withdraws (--no-deposit: leaves the vaults
                                                  empty, for trying first deposits through the site; --only id,id)
  python3 script/token-vaults-data.py --readback  AFTER a real launch: reads the real network (or, with --port N,
                                                  a fork) and checks every launched vault against this data. Reads
                                                  only; writes nothing.
"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = {**os.environ, "PATH": os.path.expanduser("~/.foundry/bin") + ":" + os.environ["PATH"], "ETH_RPC_TIMEOUT": "180"}
LOCAL, VERIFY, READBACK = "--local" in sys.argv, "--verify" in sys.argv, "--readback" in sys.argv
PORT = sys.argv[sys.argv.index("--port") + 1] if "--port" in sys.argv else "8621"
ONLY = sys.argv[sys.argv.index("--only") + 1].split(",") if "--only" in sys.argv else None
E_REAL, E_FORK = "https://rpc.elysium.kinetiq.xyz", f"http://127.0.0.1:{PORT}"


def sh(*args, ok=True):
    r = subprocess.run(list(args), capture_output=True, text=True, cwd=ROOT, env=ENV)
    if r.returncode != 0:
        if ok:
            raise SystemExit(f"{' '.join(args[:4])} failed: {r.stderr.strip()[:500]}")
        return "ERR " + r.stderr.strip()[:300]
    return r.stdout.strip()


Z = "0x0000000000000000000000000000000000000000"
FACTORY = "0x4e59b44847b379578588920cA78FbF26c0B4956C"   # the standard CREATE2 factory
MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"
OWNER = "0x822aA88543b9da39c4c3D856857379E17526C1E8"
BOT = "0x0461663d46DA68264966a0670335E3ecf0b96F3C"
CREATOR = "0x9324605c9C707b2F805CCF2AC099fCA5d561DC37"
PM = "0xE2e105d3F7209A9DA11f83cCf3E7398a753823F1"
STATE_VIEW = "0x27eD73aE0652fdCf71d6793412A7525f32bE9dfE"
WHYPE = "0xbA876237B0F021A6c6D852d6c26E107997cC5E81"
USDC = "0xb47c4C8F73F009CC0C0d3f92B388d13E293F0B65"
KNTQ = "0xe45a355d9e9cAd2aD85F2d03E3eE3102A036acF0"
FEE_TO = "0xB92c756347de468d7086a97EF112801b3371a408"    # VaultFeeSplit: 20% creator wallet, 80% vault fee inbox
FEE_INBOX = "0x2AfD3850794b84205667CE2826b09FA5bf1c3a5c"
SETTER = "0x26D7857d548EBADE54212BB5482f5770ae9d2548"    # EmptyPoolPrice, live since the wANTx vault's launch
QUOTER = "0x379f556c5A748bD7cc9bAf0F7A344094Ac1814f5"    # Uniswap's V4Quoter on Elysium
DYN = 0x800000                                           # a pool whose fee its hook sets
# elyspump, a separate exchange on Elysium, runs its own copy of the pool manager and its own wrapped HYPE
ELYSPUMP_PM = "0x5fb015a49f5b35073f9ce01c2adb287a75f89600"
ELYSPUMP_WHYPE = "0x5ab377328592c03b5e7adb09254adb043f91fa11"

# The two pools that turn a HYPE or KNTQ price into dollars: native HYPE first in both.
HYPE_USDC = dict(name="HYPE/USDC", key=(Z, USDC, 3000, 60, Z), id="0xb3032695ffb0a66e6342876dd2386835471466cb2bb70f341947d98a69e265cc")
HYPE_KNTQ = dict(name="HYPE/KNTQ", key=(Z, KNTQ, 3000, 60, Z), id="0xf9b8a9101438145d62c9f03156b203c6c573931167e2d36f9061a32575706c8a")


def main_pool(c0, c1, fee, spacing, hooks, pid, manager=None):
    return dict(key=(c0, c1, fee, spacing, hooks), id=pid, manager=manager)


T = dict(  # the coins: address, the name it gives itself, and its main pool (where its price is taken from)
    MONTRA=dict(token="0x063F7Cc5339f92a5FD7BaF3D22233044FdA1F327", name="Montra", site="montramarkets.xyz",
                main=main_pool("0x063F7Cc5339f92a5FD7BaF3D22233044FdA1F327", KNTQ, DYN, 200, "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec",
                               "0x3e373dfe40db272433dca58527abac38dbd7acb0b6c92090c202a1eac7272a1d"), mainVs="KNTQ"),
    LiquidV=dict(token="0xd12609Ddb1CD18280C7C14fB2CB5091CFEa37f2D", name="LiquidV", site="liquidv.xyz",
                 main=main_pool(Z, "0xd12609Ddb1CD18280C7C14fB2CB5091CFEa37f2D", DYN, 200, "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec",
                                "0xf8fd4b7062bba1c01d8d981e982cc80a8598a787280ce0c4ef08fee659a5217a"), mainVs="HYPE"),
    **{"e/acc": dict(token="0x8df4f39d592de2aAee15838B265C2392d19A4128", name="e/acc", site="eacchype.com",
                     main=main_pool("0x8df4f39d592de2aAee15838B265C2392d19A4128", WHYPE, DYN, 200, "0xe0dEF4221b9840a610D4e7d55812a79A6431a8eC",
                                    "0xc0be17156606216257c638d839c1dd6d43955a565e0b3d6c568d79ebe82cf84c"), mainVs="HYPE")},
    ICE=dict(token="0x49c08C6Bb912f512A467a2973FB93Cb2c91436dE", name="Iceberg", site="iceberg.cash",
             main=main_pool("0x49c08C6Bb912f512A467a2973FB93Cb2c91436dE", KNTQ, DYN, 200, "0xe0dEF4221b9840a610D4e7d55812a79A6431a8eC",
                            "0x0bca58fdaab2b74491fd4b634a7a56a67a1d67f402a149d49a8438bce423d72e"), mainVs="KNTQ"),
    NUM=dict(token="0xE9C952CD198Ff412113a465D34Ff2C233F6F4ca1", name="Numpay", site="numpay.app",
             main=main_pool(Z, "0xE9C952CD198Ff412113a465D34Ff2C233F6F4ca1", DYN, 200, "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec",
                            "0x4937bb23c0503b32cf26d119cdfa5772d40a3900f5a1783437546e2e52025764"), mainVs="HYPE"),
    QUOTED=dict(token="0x66f46517D0C2CFa489bcBf776D127D59c79fA499", name="Quoted", site="betweenquotes.xyz",
                main=main_pool(ELYSPUMP_WHYPE, "0x66f46517D0C2CFa489bcBf776D127D59c79fA499", 3000, 60, "0x92cc902b9ab7cc936ea30ea80d31f43994f4a0cc",
                               "0x2dfc24f0f80c0a6c37368f4270ead84e5759b5ab22ca3b8ddf2fa85d630e4b95", manager=ELYSPUMP_PM), mainVs="HYPE"),
    TOKOS=dict(token="0xe2B8bCB648a842127eFE2a5A773b2628c11f0A2B", name="Tokos Rates", site="tokos.tech",
               main=main_pool(Z, "0xe2B8bCB648a842127eFE2a5A773b2628c11f0A2B", DYN, 200, "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec",
                              "0xaf3de72410e2851b7368c0529ef8b92c501f5ff47afce53d6bd879d5a5f532d7"), mainVs="HYPE"),
    SYMB=dict(token="0x6668AA70A1F1a9E6e096Ae73eFe21Fe876855799", name="Symbolon", site="symbolon.trade",
              main=main_pool("0x6668AA70A1F1a9E6e096Ae73eFe21Fe876855799", KNTQ, 3000, 60, "0xb854b544dc5615fee1880c898ed3ad57b42160cc",
                             "0x0ed997775a0e19a1e45483538679486d099a830e9f1abda89423577fffb829e2"), mainVs="KNTQ"),
    JELLY=dict(token="0xC6673922B09570711675873F9dbd3B389117163b", name="Jellysium", site="jellysium.com",
               main=main_pool(Z, "0xC6673922B09570711675873F9dbd3B389117163b", DYN, 200, "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec",
                              "0x794aa62a8dc864d6f81e5ee1f100ed6ed7ba53594de3fc2e38b30c1988933be8"), mainVs="HYPE"),
    BLOB=dict(token="0x547A2a9C5AF6E4372EAD794e80EaF3F42dbBaaaC", name="Blob", site="",
              main=main_pool("0x547A2a9C5AF6E4372EAD794e80EaF3F42dbBaaaC", KNTQ, DYN, 200, "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec",
                             "0xc638eead649de5e701e1534549206483207aac6fc849e8c2203122ee349070de"), mainVs="KNTQ"),
    VOLTA=dict(token="0x0f79931689Af199e7CF868ed1107bBA2C83c68f7", name="Volta", site="volta.family",
               main=main_pool(Z, "0x0f79931689Af199e7CF868ed1107bBA2C83c68f7", 0, 60, "0x3ab88ddc3cf2a012af88b60828edb4553697e5dc",
                              "0x7b182abb748bae25e2c73abd8b4cf3157d8d35a47e4b36d1ee5565ade94c3c27"), mainVs="HYPE"),
    NEST=dict(token="0xc967A6f64684F663E2dF6a43b5A1746b2B582f8e", name="Nest", site="",
              main=main_pool(WHYPE, "0xc967A6f64684F663E2dF6a43b5A1746b2B582f8e", DYN, 100, "0x98c20c2d6e3a8dd20f7a08d877a346078c453de3",
                             "0x3f30b97c710a85896dc46ff13a5484b2ad72309428751c61941294c7a2a873ce"), mainVs="HYPE"),
)

# The vaults. `fee`/`spacing`: the hookless pool the vault sits in. `cap`: whole units of the pool's second token.
# `ref`: (pool, sign) pairs; "main" is the coin's main pool. `new`: the pool is opened by the launch.
VAULTS = [
    dict(id="montra-usdc", sym="MONTRA", pair="USDC", fee=10000, spacing=200, cap=10_000, ref=[("main", 1), (HYPE_KNTQ, -1), (HYPE_USDC, 1)]),
    dict(id="liquidv-usdc", sym="LiquidV", pair="USDC", fee=48000, spacing=480, cap=3_500_000, ref=[("main", 1), (HYPE_USDC, -1)]),
    dict(id="hype-ice", sym="ICE", pair="HYPE", fee=9000, spacing=90, cap=7_500_000, ref=[(HYPE_KNTQ, 1), ("main", -1)]),
    dict(id="num-usdc", sym="NUM", pair="USDC", fee=46870, spacing=469, cap=16_000_000, ref=[("main", 1), (HYPE_USDC, -1)]),
    dict(id="quoted-usdc", sym="QUOTED", pair="USDC", fee=30000, spacing=300, cap=10_000, ref=[("main", -1), (HYPE_USDC, 1)]),
    dict(id="hype-tokos", sym="TOKOS", pair="HYPE", fee=50000, spacing=500, cap=22_000_000, ref=[("main", 1)]),
    dict(id="symb-usdc", sym="SYMB", pair="USDC", fee=50000, spacing=500, cap=10_000, ref=[("main", 1), (HYPE_KNTQ, -1), (HYPE_USDC, 1)]),
    dict(id="jelly-usdc", sym="JELLY", pair="USDC", fee=47570, spacing=476, cap=32_000_000, ref=[("main", 1), (HYPE_USDC, -1)]),
    # BLOB: the most traded of the three coins of that name
    dict(id="blob-usdc", sym="BLOB", pair="USDC", fee=35510, spacing=355, cap=10_000, ref=[("main", 1), (HYPE_KNTQ, -1), (HYPE_USDC, 1)]),
    # e/acc's only hookless pool with anything in it (USDC, 4.49%) holds buy orders only and sat 29% under the market
    # on 2026-11-28 (buying $100 of e/acc there is not possible), so a deposit there would be sold off cheaply. Its
    # main pool lists e/acc first, the vault's pool lists HYPE first: the price is the other way up (sign -1).
    dict(id="hype-eacc", sym="e/acc", pair="HYPE", fee=10000, spacing=200, cap=3_000_000, new=True, ref=[("main", -1)]),
    # VOLTA already has a hookless 1% HYPE pool, holding about $9 of somebody's liquidity at a price well off the
    # market; the helper cannot move a pool that holds anything, so this vault's pool is 0.9% (spacing 90) instead
    dict(id="hype-volta", sym="VOLTA", pair="HYPE", fee=9000, spacing=90, cap=20_000_000, new=True, ref=[("main", 1)]),
    dict(id="hype-nest", sym="NEST", pair="HYPE", fee=10000, spacing=200, cap=1_000_000, new=True, ref=[("main", 1)]),
]
RANGE_TICKS = 6000   # each side of the price
NOT_HERE = [
    {"sym": "ELO", "why": "No vault is possible. The ELO coin only lets its own pool pay it out: in any other pool, tokens could go in and never come back out."},
]

sh("forge", "build", "--silent")
BYTECODE = sh("forge", "inspect", "LiquidityVaultV2", "bytecode")
keccak = lambda x: sh("cast", "keccak", x)
pool_id = lambda k: keccak(sh("cast", "abi-encode", "f(address,address,uint24,int24,address)", k[0], k[1], str(k[2]), str(k[3]), k[4]))

for p in (HYPE_USDC, HYPE_KNTQ):
    assert pool_id(p["key"]) == p["id"], p["name"]
for sym, t in T.items():
    assert pool_id(t["main"]["key"]) == t["main"]["id"], f"{sym}: the main pool's id does not follow from its key"

for v in VAULTS:
    t = T[v["sym"]]
    tok = t["token"]
    if v["pair"] == "HYPE":
        c0, c1 = Z, tok                       # native HYPE always sorts first
    else:
        c0, c1 = (tok, USDC) if int(tok, 16) < int(USDC, 16) else (USDC, tok)
    v["key"] = (c0, c1, v["fee"], v["spacing"], Z)
    v["pool"] = pool_id(v["key"])
    v["coinFirst"] = c0.lower() == tok.lower()
    v["dec0"], v["dec1"] = (18 if c0 != USDC else 6), (18 if c1 != USDC else 6)
    v["width"] = max(2, round(RANGE_TICKS / v["spacing"]))
    v["capRaw"] = v["cap"] * 10 ** v["dec1"]
    v["capIn"] = "USDC" if c1 == USDC else v["sym"]
    v["name"] = f"HYPE-{v['sym']}" if v["pair"] == "HYPE" else f"{v['sym']}-USDC"
    v["shareName"], v["shareSymbol"] = f"Xtrahype Vault {v['name']} v2", f"lrv{v['name']}-2"
    v["saltText"] = f"liquidreserve.xyz {v['name']} vault v2"
    v["salt"] = keccak(v["saltText"])
    key = "(" + ",".join(str(x) for x in v["key"]) + ")"
    v["keyText"] = key
    v["args"] = sh("cast", "abi-encode",
                   "f(((address,address,uint24,int24,address),address,address,address,address,address,string,string,int24,int24,uint256))",
                   f"({key},{PM},{FEE_TO},{WHYPE},{OWNER},{BOT},{v['shareName']},{v['shareSymbol']},{v['width']},{v['width']},{v['capRaw']})")
    init = BYTECODE + v["args"][2:]
    v["vault"] = sh("cast", "to-check-sum-address", "0x" + keccak("0xff" + FACTORY[2:] + v["salt"][2:] + keccak(init)[2:])[-40:])
    v["data"] = v["salt"] + init[2:]
    v["legs"] = [dict(pool=(t["main"] if p == "main" else p)["id"], sign=s, manager=(t["main"] if p == "main" else p).get("manager"),
                      name=(f"{v['sym']}'s main pool" if p == "main" else p["name"])) for p, s in v["ref"]]
    # the most the pool may sit from the main market before the bot refuses to move the vault's range: the pool's own
    # fee (nobody can profit from closing a smaller gap) plus room for the main pool's fee
    v["bandPct"] = max(5, round(v["fee"] / 10000 + 4))

SEL = {k: sh("cast", "sig", s) for k, s in {
    "set": "set((address,address,uint24,int24,address),uint160)", "getSlot0": "getSlot0(bytes32)", "getLiquidity": "getLiquidity(bytes32)",
    "extsload": "extsload(bytes32)",
}.items()}
slot0_slot = lambda pid: keccak(sh("cast", "abi-encode", "f(bytes32,uint256)", pid, "6"))   # where a pool manager keeps a pool's price


def new_pool_price(v, main_sqrt):
    """The sqrtPriceX96 a new pool (HYPE first) is put at: the main pool's, turned over if that pool lists the coin first."""
    t = T[v["sym"]]
    assert v["pair"] == "HYPE" and t["mainVs"] == "HYPE", "a new pool takes its price from a main pool against HYPE"
    return (1 << 192) // main_sqrt if t["main"]["key"][0].lower() == t["token"].lower() else main_sqrt


def write(local, gas=None):
    # gas figures measured by an earlier --verify are kept: from the page's data, or else from the deployment record
    old = {}
    for old_path in (os.path.join(ROOT, "site", "tools", "token-vaults-data.json"),
                     os.path.join(ROOT, "deployments", "elysium-99901", "token-vaults-launch-data.json")):
        if os.path.exists(old_path):
            for ov in json.load(open(old_path)).get("vaults", []):
                for s in ov["steps"]:
                    if s.get("gasEstimate"):
                        old[s["id"]] = s["gasEstimate"]
            break
    gas = {**old, **(gas or {})}
    out_vaults = []
    for v in VAULTS:
        t = T[v["sym"]]
        steps = []
        if v.get("new"):
            steps.append({"id": v["id"] + ":pool", "title": f"Open the {v['name']} pool at the market price", "build": "price"})
        steps.append({"id": v["id"] + ":vault", "title": f"Create the {v['name']} vault", "to": FACTORY, "data": v["data"], "value": "0x0", "creates": v["vault"]})
        for s in steps:
            if gas.get(s["id"]):
                s["gasEstimate"] = int(gas[s["id"]])
        out_vaults.append({
            "id": v["id"], "name": v["name"], "sym": v["sym"], "coin": t["name"], "coinSite": t["site"], "token": t["token"], "pair": v["pair"],
            "new": bool(v.get("new")), "coinFirst": v["coinFirst"], "dec0": v["dec0"], "dec1": v["dec1"],
            "key": {"currency0": v["key"][0], "currency1": v["key"][1], "fee": v["fee"], "tickSpacing": v["spacing"], "hooks": Z},
            "pool": v["pool"], "vault": v["vault"], "shareName": v["shareName"], "shareSymbol": v["shareSymbol"],
            "cap": str(v["capRaw"]), "capIn": v["capIn"], "width": v["width"], "bandPct": v["bandPct"],
            "main": {"pool": t["main"]["id"], "vs": t["mainVs"], "manager": t["main"]["manager"], "slot": slot0_slot(t["main"]["id"]),
                     "coinFirst": t["main"]["key"][0].lower() == t["token"].lower()},
            "legs": [{**l, "slot": slot0_slot(l["pool"])} for l in v["legs"]],
            "steps": steps,
        })
    data = {
        "chains": {"99901": {"name": "Elysium", "rpc": E_FORK if local else E_REAL, "explorer": "https://elyscan.live"}},
        "owner": OWNER, "keeper": BOT, "creator": CREATOR, "factory": FACTORY, "multicall": MULTICALL3,
        "feeTo": FEE_TO, "feeInbox": FEE_INBOX, "poolManager": PM, "stateView": STATE_VIEW, "priceSetter": SETTER, "whype": WHYPE, "usdc": USDC,
        "hypeUsdc": HYPE_USDC["id"], "hypeKntq": HYPE_KNTQ["id"], "hypeUsdcSlot": slot0_slot(HYPE_USDC["id"]), "hypeKntqSlot": slot0_slot(HYPE_KNTQ["id"]),
        "sel": SEL, "vaults": out_vaults,
        "notHere": NOT_HERE,
    }
    out = os.path.join(ROOT, "site", "tools", "token-vaults-data.local.json" if local else "token-vaults-data.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(data, open(out, "w"), indent=2)
    if not local:
        record = {**data, "constructorArgs": {v["id"]: v["args"] for v in VAULTS}, "salts": {v["id"]: v["saltText"] for v in VAULTS}}
        json.dump(record, open(os.path.join(ROOT, "deployments", "elysium-99901", "token-vaults-launch-data.json"), "w"), indent=2)
    return out


for v in VAULTS:
    print(f"{v['name']:<13}{'new pool' if v.get('new') else 'joins   '} {v['fee'] / 10000:g}% pool {v['pool'][:12]}…  vault {v['vault']}")

# ---------------------------------------------------------------- reading a chain

RPC = E_FORK if (VERIFY or ("--port" in sys.argv and READBACK)) else E_REAL
PACE = 0 if RPC == E_FORK else 0.16     # the public RPC allows about 7 requests a second


def call(to, sig, *a, ok=True):
    time.sleep(PACE)
    return sh("cast", "call", to, sig, *a, "--rpc-url", RPC, ok=ok)


def code(a):
    time.sleep(PACE)
    return sh("cast", "code", a, "--rpc-url", RPC)


def slot0(pid, manager=None):
    """(sqrtPriceX96, tick) of a pool, read from the pool manager's own storage (works for elyspump's manager too)."""
    w = int(call(manager or PM, "extsload(bytes32)(bytes32)", slot0_slot(pid)), 16)
    tick = (w >> 160) & 0xFFFFFF
    return w & ((1 << 160) - 1), tick - (1 << 24) if tick >= 1 << 23 else tick


def expected_tick(v):
    return sum(l["sign"] * slot0(l["pool"], l["manager"])[1] for l in v["legs"])


bad = 0


def check(label, got, want=True):
    global bad
    okay = str(got).lower() == str(want).lower()
    bad += 0 if okay else 1
    print(("  ok   " if okay else "  FAIL ") + label + ("" if okay else f": got {got}, want {want}"))


def settings(v):
    """Every setting of a created vault against this data, and its code against the local build of the frozen source."""
    vault, t = v["vault"], T[v["sym"]]
    for label, got, want in [
        ("fee recipient = VaultFeeSplit", call(vault, "feeRecipient()(address)"), FEE_TO),
        ("owner = owner wallet", call(vault, "owner()(address)"), OWNER),
        ("no handover of ownership pending", call(vault, "pendingOwner()(address)"), Z),
        ("keeper = the bot", call(vault, "keeper()(address)"), BOT),
        ("token0", call(vault, "token0()(address)"), WHYPE if v["key"][0] == Z else v["key"][0]),
        ("token1", call(vault, "token1()(address)"), v["key"][1]),
        ("pool id", call(vault, "poolId()(bytes32)"), v["pool"]),
        ("HYPE pool" if v["pair"] == "HYPE" else "not a HYPE pool", call(vault, "nativePool()(bool)"), "true" if v["pair"] == "HYPE" else "false"),
        ("performance fee 20%", call(vault, "PERFORMANCE_FEE_BPS()(uint256)").split()[0], 2000),
        (f"range widths {v['width']} / {v['width']}", call(vault, "mainWidth()(int24)") + "/" + call(vault, "altWidth()(int24)"), f"{v['width']}/{v['width']}"),
        (f"cap {v['cap']:,} {v['capIn']} of value", call(vault, "depositCap()(uint256)").split()[0], v["capRaw"]),
        ("deposits open", call(vault, "depositsPaused()(bool)"), "false"),
        (f"shares have {v['dec1']} decimals", call(vault, "decimals()(uint8)"), v["dec1"]),
        ("name", call(vault, "name()(string)"), f'"{v["shareName"]}"'),
        ("symbol", call(vault, "symbol()(string)"), f'"{v["shareSymbol"]}"'),
    ]:
        check(label, got, want)
    art = json.load(open(os.path.join(ROOT, "out", "LiquidityVaultV2.sol", "LiquidityVaultV2.json")))["deployedBytecode"]
    live_code, local_code = bytearray.fromhex(code(vault)[2:]), bytearray.fromhex(art["object"][2:])
    for places in art["immutableReferences"].values():
        for r in places:
            for c in (live_code, local_code):
                if len(c) >= r["start"] + r["length"]:
                    c[r["start"]:r["start"] + r["length"]] = bytes(r["length"])
    check("its code is the local build of the frozen source, byte for byte", live_code == local_code)


if READBACK:
    print("reading", RPC)
    check("VaultFeeSplit pays 20% to the creator wallet", call(FEE_TO, "recipientA()(address)") + " " + call(FEE_TO, "bpsA()(uint16)"), CREATOR + " 2000")
    check("and the rest to the vault fee inbox", call(FEE_TO, "recipientB()(address)"), FEE_INBOX)
    launched = []
    for v in VAULTS:
        if ONLY and v["id"] not in ONLY:
            continue
        sqrt_p, tick = slot0(v["pool"])
        if code(v["vault"]) == "0x":
            print(f"{v['name']}: NOT LAUNCHED" + (" (its pool is not open either)" if sqrt_p == 0 else ""))
            continue
        launched.append(v["id"])
        print(f"{v['name']}: launched at {v['vault']}")
        settings(v)
        off = (1.0001 ** (tick - expected_tick(v)) - 1) * 100
        print(f"  pool is {off:+.2f}% from {v['sym']}'s main market; shares in issue {int(call(v['vault'], 'totalSupply()(uint256)').split()[0]) / 10 ** v['dec1']:,.6f}")
    print(f"{len(launched)} of {len(VAULTS)} launched: {', '.join(launched) or 'none'}")
    print("ALL GOOD" if bad == 0 else f"{bad} FAILED")
    sys.exit(1 if bad else 0)

print("wrote", os.path.relpath(write(False), ROOT))
if LOCAL or VERIFY:
    print("wrote", os.path.relpath(write(True), ROOT))

if VERIFY:
    WHO = "0x00000000000000000000000000000000000A11ce"    # any wallet
    USER = "0x00000000000000000000000000000000000B0b01"   # a depositor
    rpc = lambda m, *a: sh("cast", "rpc", m, *a, "--rpc-url", E_FORK)
    rpc("anvil_autoImpersonateAccount", "true")
    for a in (WHO, USER, PM, BOT, ELYSPUMP_PM):
        rpc("anvil_setBalance", a, hex(10**22))
    rpc("anvil_mine", "0x1")
    check("the fork is Elysium", sh("cast", "chain-id", "--rpc-url", E_FORK), 99901)
    check("the price helper is live and bound to the pool manager", call(SETTER, "poolManager()(address)"), PM)
    check("VaultFeeSplit pays 20% to the creator wallet", call(FEE_TO, "recipientA()(address)") + " " + call(FEE_TO, "bpsA()(uint16)"), CREATOR + " 2000")
    check("and the rest to the vault fee inbox", call(FEE_TO, "recipientB()(address)"), FEE_INBOX)
    hype_usd = (slot0(HYPE_USDC["id"])[0] / 2**96) ** 2 * 10**12
    kntq_usd = hype_usd / ((slot0(HYPE_KNTQ["id"])[0] / 2**96) ** 2)
    gas = {}

    def send(frm, to, data_or_sig, *a, value=0, limit=None, ok=True):
        r = sh("cast", "send", "--unlocked", "--from", frm, to, data_or_sig, *a, "--value", str(value), "--gas-limit", str(limit or 9_000_000), "--rpc-url", E_FORK, "--json", ok=ok)
        return {"status": "ERR", "err": r} if r.startswith("ERR") else json.loads(r)

    estimate = lambda frm, to, data: int(sh("cast", "estimate", "--from", frm, to, data, "--rpc-url", E_FORK))
    bal = lambda tok, who: int(sh("cast", "balance", who, "--rpc-url", E_FORK)) if tok == Z else int(call(tok, "balanceOf(address)(uint256)", who).split()[0])

    for v in VAULTS:
        if ONLY and v["id"] not in ONLY:
            continue
        t, vault, key = T[v["sym"]], v["vault"], v["keyText"]
        print(f"== {v['name']} ({t['name']}, {t['token']})")
        check(f"the coin calls itself {t['name']}", call(t["token"], "name()(string)"), f'"{t["name"]}"')
        check(f"its symbol is {v['sym']}", call(t["token"], "symbol()(string)"), f'"{v["sym"]}"')
        check("it has 18 decimals", call(t["token"], "decimals()(uint8)"), 18)
        check("fresh fork: the vault is not there yet", code(vault), "0x")
        main_sqrt, main_tick = slot0(t["main"]["id"], t["main"]["manager"])
        check("its main pool has a price", main_sqrt > 0)
        sqrt_p, tick = slot0(v["pool"])
        if v.get("new"):
            empty = int(call(STATE_VIEW, "getLiquidity(bytes32)(uint128)", v["pool"]).split()[0]) == 0
            check("fresh fork: the pool is not open yet" if sqrt_p == 0 else "fresh fork: the pool was opened by somebody before and holds nothing at its price", empty)
            if sqrt_p == 0:
                check("before the pool exists the vault cannot be created", sh("cast", "estimate", "--from", WHO, FACTORY, v["data"], "--rpc-url", E_FORK, ok=False).startswith("ERR"))
            # step 1: the pool, at the main pool's price
            target = new_pool_price(v, main_sqrt)
            data = sh("cast", "calldata", "set((address,address,uint24,int24,address),uint160)", key, str(target))
            gas[v["id"] + ":pool"] = estimate(WHO, SETTER, data)
            send(WHO, SETTER, data)
            sqrt_p, tick = slot0(v["pool"])
            check(f"step 1 puts the pool at the main pool's price (estimate {gas[v['id'] + ':pool']:,})", sqrt_p, target)
            check("nothing is in the pool", call(STATE_VIEW, "getLiquidity(bytes32)(uint128)", v["pool"]).split()[0], 0)
        else:
            check("the pool exists and other people's liquidity is in it at the price", int(call(STATE_VIEW, "getLiquidity(bytes32)(uint128)", v["pool"]).split()[0]) > 0)
        off = (1.0001 ** (tick - expected_tick(v)) - 1) * 100
        check(f"the pool is within {v['bandPct']}% of the coin's main market ({off:+.2f}%)", abs(off) <= v["bandPct"])
        gas[v["id"] + ":vault"] = estimate(WHO, FACTORY, v["data"])
        send(WHO, FACTORY, v["data"])
        check(f"the vault is created at {vault} (estimate {gas[v['id'] + ':vault']:,})", code(vault) != "0x")
        settings(v)
        check("no shares in issue", call(vault, "totalSupply()(uint256)").split()[0], 0)
        if "--no-deposit" in sys.argv:
            continue

        # a first deposit of about $50 a side, by someone who holds both tokens
        c0, c1 = v["key"][0], v["key"][1]
        # dollars per smallest unit, the coin priced from the vault's own pool (that is the price a deposit goes in at)
        pool_px = (slot0(v["pool"])[0] / 2**96) ** 2      # raw second token per raw first token
        pair_raw = 1e-6 if v["pair"] == "USDC" else hype_usd / 1e18
        coin_raw = pair_raw * pool_px if v["coinFirst"] else pair_raw / pool_px
        usd_raw = lambda tok: coin_raw if tok.lower() == t["token"].lower() else pair_raw
        if not v.get("new"):
            # other people's liquidity must be there on both sides of the price: $25 can be sold each way
            for zero_for_one, amt in ((True, int(25 / usd_raw(c0))), (False, int(25 / usd_raw(c1)))):
                q = call(QUOTER, "quoteExactInputSingle(((address,address,uint24,int24,address),bool,uint128,bytes))(uint256,uint256)", f"({key},{'true' if zero_for_one else 'false'},{amt},0x)", ok=False)
                check(f"$25 of the pool's {'first' if zero_for_one else 'second'} token can be sold there", not q.startswith("ERR"))
        a0, a1 = int(50 / usd_raw(c0)), int(50 / usd_raw(c1))
        holder = ELYSPUMP_PM if v["sym"] == "QUOTED" else PM     # whoever holds plenty of the coin on the fork
        for tok, amt in ((c0, a0), (c1, a1)):
            if tok == Z:
                continue
            before = bal(tok, USER)
            send(PM if tok == USDC else holder, tok, "transfer(address,uint256)", USER, str(2 * amt))
            check(f"a transfer of {'USDC' if tok == USDC else v['sym']} arrives in full (no transfer tax)", bal(tok, USER) - before, 2 * amt)
            send(USER, tok, "approve(address,uint256)", vault, str(2**255))
        b0, b1 = bal(c0, USER), bal(c1, USER)
        r = send(USER, vault, "deposit(uint256,uint256,uint256,address)", "1", str(a0), str(a1), USER, value=a0 if c0 == Z else 0, ok=False)
        check(f"a first deposit of about $50 a side goes in ({int(r.get('gasUsed', '0x0'), 16):,} gas)", r["status"], "0x1")
        if r["status"] != "0x1":
            print("       ", r.get("err", "")[:300])
            continue
        main = [int(x.split()[0]) for x in call(vault, "main()(int24,int24,uint128)").split("\n")]
        tick = slot0(v["pool"])[1]
        check("the main range holds liquidity around the price", main[2] > 0 and main[0] <= tick < main[1])
        check(f"the range is about {RANGE_TICKS:,} ticks either side", abs((main[1] - main[0]) / 2 - RANGE_TICKS) <= v["spacing"])
        value = int(call(vault, "totalValue()(uint256)").split()[0]) * usd_raw(c1)
        check(f"the vault counts its value (${value:,.2f}) within 1.5% of what went in", abs(value / 100 - 1) < 0.015)
        check("anyone can compound", send(WHO, vault, "harvest()", ok=False)["status"], "0x1")
        refused = lambda r: r["status"] in ("ERR", "0x0")
        check("nobody but the keeper can move the range", refused(send(WHO, vault, "rebalance(int24,int24)", str(tick), "20", ok=False)))
        r = send(BOT, vault, "rebalance(int24,int24)", str(tick), "20", ok=False)
        check(f"the keeper (the bot's wallet) can ({int(r.get('gasUsed', '0x0'), 16):,} gas)", r["status"], "0x1")
        check("nobody but the owner can change the cap", refused(send(WHO, vault, "setDepositCap(uint256)", "1", ok=False)))
        check("the cap is still as set", call(vault, "depositCap()(uint256)").split()[0], v["capRaw"])
        shares = int(call(vault, "balanceOf(address)(uint256)", USER).split()[0])
        r = send(USER, vault, "withdraw(uint256,uint256,uint256,address,bool)", str(shares), "0", "0", USER, "true", ok=False)
        check("the depositor withdraws everything", r["status"], "0x1")
        back = (bal(c0, USER) - b0) * usd_raw(c0) + (bal(c1, USER) - b1) * usd_raw(c1)
        check(f"and is back within 1.5% of where they started (${back:+.3f} on $100)", abs(back) < 1.5)
    print("gas:", gas)
    write(False, gas)
    write(True, gas)
    print("ALL GOOD" if bad == 0 else f"{bad} FAILED")
    sys.exit(1 if bad else 0)
