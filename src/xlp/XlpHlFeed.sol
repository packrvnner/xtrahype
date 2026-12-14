// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IPriceOracle} from "../interfaces/IPriceOracle.sol";

interface IXlpSettle {
    function settle(uint64 cutoff) external;
}

/// @title XlpHlFeed (lives on Elysium)
/// @notice HYPE's price in USDC from Hyperliquid itself: HyperCore's oracle price (the validators' median of the big
/// exchanges), read on HyperEVM by `HlPriceSender` and sent here. Only messages from that sender count (Elysium shows
/// its aliased address as the caller), so no key, not even the bot's or the owner's, can set a price, and no pool on
/// Elysium can move it. Anyone may send a fresh price from HyperEVM; it arrives in about 15-30 seconds.
///
/// In order. Each message carries the sender's sequence number; prices are applied strictly in that order (one that
/// arrives early waits here for the ones before it). So the price that settles a request is fixed when it is read on
/// HyperEVM: holding a message back, or landing it late, changes nothing but the timing.
///
/// Settling the vault. Each price applied settles the vault's requests made at least `settleGap` seconds before it was
/// read on HyperEVM, at that price, in the same transaction. So a request is always priced at a price that did not
/// exist when it was made. A price more than `maxJump` away from the last one is applied but settles nothing (the
/// next one does), and a price whose size decimals are not the expected ones is skipped: a change on Hyperliquid's
/// side cannot settle anything at a wrong scale.
///
/// Quotes use the last price for `maxAge` seconds after it was read (a settlement always uses the price it applies, even
/// one that arrived late). The owner can change the sender, the perp, the
/// decimals, the vault and these windows (within bounds), and skip a message lost on the way (a ticket that expired).
contract XlpHlFeed is IPriceOracle, Ownable2Step {
    uint256 public constant SETTLE_GAS = 3_200_000; // a message must bring this much gas to apply a price (a full
    // settlement with 16 positions measured 2.57M)

    address public immutable token; // WHYPE (HYPE)
    address public immutable usd; // USDC
    uint256 private immutable tokenUnit;
    uint256 private immutable usdUnit;

    address public sender; // HlPriceSender's aliased address, as Elysium shows it
    uint32 public index; // HyperCore perp index of HYPE
    uint8 public pxDecimals; // 6 - szDecimals
    IXlpSettle public vault;
    uint32 public maxAge = 300;
    uint32 public settleGap = 30;
    uint16 public maxJumpBps = 1000;

    uint64 public nextSeq = 1; // the next message to apply
    uint64 public lastSeen; // the highest message number that has arrived
    struct Message {
        uint32 index;
        uint64 px;
        uint8 szDecimals;
        uint64 time;
    }
    mapping(bytes32 => Message) private waiting; // keccak(sender, seq) -> a message that arrived early

    uint64 public price; // USDC per HYPE, `pxDecimals` decimals
    uint64 public priceTime; // when it was read on HyperEVM
    uint64 public arrivedAt; // when it was applied here
    bool private settling; // while the vault settles at the price being applied, however old

    event Recorded(uint64 indexed seq, uint64 px, uint64 time, bool settled);
    event Skipped(uint64 indexed seq);
    event SourceSet(address sender, uint32 index, uint8 pxDecimals);
    event VaultSet(address vault);
    event WindowsSet(uint32 maxAge, uint32 settleGap, uint16 maxJumpBps);

    error NotSender();
    error TooLittleGas();
    error StalePrice(uint256 age);
    error BadToken();
    error BadLimit();

    constructor(
        address owner_,
        address token_,
        address usd_,
        uint8 tokenDecimals,
        uint8 usdDecimals,
        address sender_,
        uint32 index_,
        uint8 pxDecimals_
    ) Ownable(owner_) {
        token = token_;
        usd = usd_;
        tokenUnit = 10 ** tokenDecimals;
        usdUnit = 10 ** usdDecimals;
        _setSource(sender_, index_, pxDecimals_);
    }

    /// @notice Called by the HyperEVM sender's messages only. Never refuses a message for what it says (that would
    /// stop the sequence); a message without enough gas is refused, to be run again with more.
    function record(uint64 seq, uint32 index_, uint64 px, uint8 szDecimals, uint64 time) external {
        if (msg.sender != sender) revert NotSender();
        if (gasleft() < SETTLE_GAS + 60_000) revert TooLittleGas(); // enough to store it and still apply it
        if (seq < nextSeq) return; // already applied or skipped
        if (seq > lastSeen) lastSeen = seq;
        waiting[_key(seq)] = Message(index_, px, szDecimals, time);
        _process();
    }

    /// @notice Applies the waiting messages that are next in order (anyone may call, if one is left waiting).
    function process() external {
        _process();
    }

    /// @notice True while a message waits here for an earlier one (one is on its way, or stuck): the vault refuses
    /// cancellations then, so nobody can see the price coming and cancel instead.
    function busy() external view returns (bool) {
        return lastSeen >= nextSeq;
    }

    function _key(uint64 seq) private view returns (bytes32) {
        return keccak256(abi.encode(sender, seq));
    }

    function _process() private {
        while (gasleft() >= SETTLE_GAS) {
            bytes32 k = _key(nextSeq);
            Message memory m = waiting[k];
            if (m.time == 0) return;
            delete waiting[k];
            _apply(nextSeq++, m);
        }
    }

    function _apply(uint64 seq, Message memory m) private {
        // another perp, another scale, nothing, not newer, or from the future (clocks may differ a little): skipped
        if (
            m.index != index || m.szDecimals + pxDecimals != 6 || m.px == 0 || m.time <= priceTime
                || m.time > block.timestamp + 5
        ) {
            emit Skipped(seq);
            return;
        }
        uint64 last = price;
        bool jump = last != 0 && (m.px > last ? m.px - last : last - m.px) * 10_000 > uint256(last) * maxJumpBps;
        price = m.px;
        priceTime = m.time;
        arrivedAt = uint64(block.timestamp);
        bool settled;
        if (!jump && address(vault) != address(0)) {
            settling = true;
            uint256 g = gasleft();
            try vault.settle(m.time - settleGap) {
                settled = true;
            } catch {
                // out of gas (only 1/64 left): refuse the whole message so it can be run again with more gas, rather
                // than apply the price without settling (that would let whoever runs it choose the next price)
                if (gasleft() <= g / 64 + 10_000) revert TooLittleGas();
            }
            settling = false;
        }
        emit Recorded(seq, m.px, m.time, settled);
    }

    function quote(address tokenIn, address tokenOut, uint256 amountIn) external view returns (uint256) {
        uint256 age = block.timestamp > priceTime ? block.timestamp - priceTime : 0;
        if (price == 0 || (age > maxAge && !settling)) revert StalePrice(age);
        uint256 scale = 10 ** pxDecimals;
        if (tokenIn == token && tokenOut == usd) return Math.mulDiv(amountIn, uint256(price) * usdUnit, tokenUnit * scale);
        if (tokenIn == usd && tokenOut == token) return Math.mulDiv(amountIn, tokenUnit * scale, uint256(price) * usdUnit);
        revert BadToken();
    }

    // ---- owner

    /// @notice `startSeq`: the sender's next message number (1 for a new sender; HlPriceSender.sent(feed) + 1 for one
    /// used before).
    function setSource(address sender_, uint32 index_, uint8 pxDecimals_, uint64 startSeq) external onlyOwner {
        _setSource(sender_, index_, pxDecimals_);
        if (startSeq == 0) revert BadLimit();
        nextSeq = startSeq;
        lastSeen = startSeq - 1;
    }

    function _setSource(address sender_, uint32 index_, uint8 pxDecimals_) private {
        if (pxDecimals_ > 6) revert BadLimit();
        sender = sender_;
        index = index_;
        pxDecimals = pxDecimals_;
        price = 0;
        nextSeq = 1;
        lastSeen = 0;
        emit SourceSet(sender_, index_, pxDecimals_);
    }

    /// @notice Gives up on message `seq`, which must be the next one (lost on the way: an expired ticket), and applies
    /// what waits behind it. Use only once its ticket has expired; while it can still be run, run it.
    function skipNext(uint64 seq) external onlyOwner {
        if (seq != nextSeq) revert BadLimit();
        emit Skipped(nextSeq++);
        _process();
    }

    function setVault(IXlpSettle vault_) external onlyOwner {
        vault = vault_;
        emit VaultSet(address(vault_));
    }

    /// @notice maxAge 60 s to 1 hour; settleGap 20 s to 5 minutes; maxJump 1% to 50%.
    function setWindows(uint32 maxAge_, uint32 settleGap_, uint16 maxJumpBps_) external onlyOwner {
        if (maxAge_ < 60 || maxAge_ > 3600 || settleGap_ < 20 || settleGap_ > 300 || maxJumpBps_ < 100 || maxJumpBps_ > 5000) {
            revert BadLimit();
        }
        maxAge = maxAge_;
        settleGap = settleGap_;
        maxJumpBps = maxJumpBps_;
        emit WindowsSet(maxAge_, settleGap_, maxJumpBps_);
    }
}
