// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {IPoolManager} from "v4-core/src/interfaces/IPoolManager.sol";
import {PoolKey} from "v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "v4-core/src/types/PoolId.sol";
import {Currency} from "v4-core/src/types/Currency.sol";
import {BeforeSwapDelta, BeforeSwapDeltaLibrary} from "v4-core/src/types/BeforeSwapDelta.sol";
import {LPFeeLibrary} from "v4-core/src/libraries/LPFeeLibrary.sol";
import {StateLibrary} from "v4-core/src/libraries/StateLibrary.sol";
import {FullMath} from "v4-core/src/libraries/FullMath.sol";
import {IPriceOracle} from "../interfaces/IPriceOracle.sol";

/// @notice A router that tells hooks who its caller is (the Uniswap v4 periphery convention).
interface IMsgSender {
    function msgSender() external view returns (address);
}

/// @title XtraHook
/// @notice The Uniswap v4 hook for XtraHYPE's own pools: a dynamic fee that stays low for ordinary trades and rises
/// for flow that is likely to be arbitrage against the pool's liquidity providers.
///
/// The fee of each swap is the largest of:
/// - the pool's base fee (low, so routers and aggregators send ordinary flow here);
/// - the size fee, when the swap's specified amount reaches the pool's size threshold;
/// - the drift fee, when the pool's price is off a reference price by more than the pool's tolerance and the swap
///   moves the pool toward the reference (the trade that takes the stale price from the liquidity providers): the
///   gap itself plus a margin, so the arbitrage pays the providers what it would otherwise take from them;
/// all capped at the pool's maximum fee. Owner-listed accounts (the XLP vault and its rebalancer) pay nothing, so
/// they can re-center the pool cheaply. `getCurrentFee` gives the same figure, so routers can quote without guessing.
///
/// The reference price is any IPriceOracle the owner approves (a time-weighted average, or a price the bot keeps
/// fresh). A lagging reference makes the drift fee less accurate (by up to how far it lags); a reference that does not
/// answer (stale, broken) charges the pool's maximum fee in both directions until it answers again.
///
/// Who can change what (nothing is fixed for good): the owner, at once, everything: which accounts pay no fee, which
/// routers are trusted to name their caller, which price sources may be used, the manager, the highest fee the
/// manager may set, and every pool setting. The manager (the bot) may create pools on this hook and set their fee
/// settings up to the owner's cap, and pick a reference from the owner's approved list. A stolen bot key can make
/// fees too high or too low but can never trade at zero fee or move any money: the hook holds none.
/// The same code can be created on any chain with a Uniswap v4 PoolManager. Unaudited.
contract XtraHook is Ownable2Step {
    using PoolIdLibrary for PoolKey;
    using StateLibrary for IPoolManager;

    struct PoolConfig {
        bool live; // set when the pool is created through this hook
        uint24 baseFee; // pips (1 = 0.0001%): the fee for ordinary swaps
        uint24 sizeFee; // fee once the specified amount reaches the threshold
        uint24 maxFee; // cap on any fee in this pool
        uint24 driftTolerance; // pips of price gap before the drift fee applies
        uint24 driftMargin; // pips added to the gap
        uint128 sizeThreshold0; // in currency0 units, for swaps that specify currency0
        uint128 sizeThreshold1; // in currency1 units, for swaps that specify currency1
        IPriceOracle oracle; // reference price (zero: no drift fee)
        uint128 probe0; // amount of currency0 used to compare prices
    }

    IPoolManager public immutable poolManager;
    /// @notice The wrapped native token, used to ask the reference about a native-currency pool.
    address public immutable wrappedNative;

    address public manager;
    /// @notice Highest fee (pips) the manager may set anywhere. The owner may set up to 100%.
    uint24 public managerMaxFee;

    mapping(PoolId => PoolConfig) public pools;
    /// @notice Accounts that swap at zero fee (the XLP vault, its rebalancer).
    mapping(address => bool) public feeExempt;
    /// @notice Routers trusted to report their caller through `msgSender()`, so an exempt account can use them.
    mapping(address => bool) public trustedRouter;
    /// @notice Price sources the owner allows as references.
    mapping(address => bool) public approvedOracle;

    event PoolConfigured(PoolId indexed id, PoolConfig config);
    event FeeExemptSet(address indexed account, bool exempt);
    event TrustedRouterSet(address indexed router, bool trusted);
    event OracleApproved(address indexed oracle, bool approved);
    event ManagerSet(address indexed manager, uint24 managerMaxFee);

    error NotPoolManager();
    error NotManager();
    error NotDynamicFee();
    error NotAllowedToCreate(address sender);
    error UnknownPool();
    error BadFee();
    error OracleNotApproved(address oracle);

    modifier onlyPoolManager() {
        if (msg.sender != address(poolManager)) revert NotPoolManager();
        _;
    }

    modifier onlyManagerOrOwner() {
        if (msg.sender != manager && msg.sender != owner()) revert NotManager();
        _;
    }

    constructor(address owner_, IPoolManager poolManager_, address wrappedNative_, address manager_, uint24 managerMaxFee_)
        Ownable(owner_)
    {
        poolManager = poolManager_;
        wrappedNative = wrappedNative_;
        _setManager(manager_, managerMaxFee_);
    }

    // ---------------------------------------------------------------------
    // Hook calls
    // ---------------------------------------------------------------------

    /// @dev Only dynamic-fee pools, created by the owner or the manager, with settings already chosen for the pool.
    function beforeInitialize(address sender, PoolKey calldata key, uint160) external onlyPoolManager returns (bytes4) {
        if (!LPFeeLibrary.isDynamicFee(key.fee)) revert NotDynamicFee();
        if (sender != owner() && sender != manager) revert NotAllowedToCreate(sender);
        PoolId id = key.toId();
        if (pools[id].maxFee == 0) revert UnknownPool(); // configure first, then create
        pools[id].live = true;
        return this.beforeInitialize.selector;
    }

    function beforeSwap(address sender, PoolKey calldata key, IPoolManager.SwapParams calldata params, bytes calldata)
        external
        view
        onlyPoolManager
        returns (bytes4, BeforeSwapDelta, uint24)
    {
        uint24 fee = getCurrentFee(key, params, sender);
        return (this.beforeSwap.selector, BeforeSwapDeltaLibrary.ZERO_DELTA, fee | LPFeeLibrary.OVERRIDE_FEE_FLAG);
    }

    // ---------------------------------------------------------------------
    // The fee
    // ---------------------------------------------------------------------

    /// @notice The fee (pips) a swap with `params`, sent to the PoolManager by `sender`, pays right now.
    function getCurrentFee(PoolKey calldata key, IPoolManager.SwapParams calldata params, address sender)
        public
        view
        returns (uint24 fee)
    {
        PoolId id = key.toId();
        PoolConfig memory c = pools[id];
        if (!c.live) revert UnknownPool();
        if (isFeeExempt(sender)) return 0;

        fee = c.baseFee;

        // size: the currency the swap specifies is the input for exact-in, the output for exact-out
        bool exactIn = params.amountSpecified < 0;
        uint256 amount = exactIn ? uint256(-params.amountSpecified) : uint256(params.amountSpecified);
        bool specifies0 = exactIn == params.zeroForOne;
        uint256 threshold = specifies0 ? c.sizeThreshold0 : c.sizeThreshold1;
        if (threshold != 0 && amount >= threshold && c.sizeFee > fee) fee = c.sizeFee;

        // drift: charge the gap to a swap that closes it
        if (address(c.oracle) != address(0)) {
            (uint24 gap, bool poolAbove) = priceGap(key);
            // no reference: the maximum fee, whichever way (nobody can trade a stale pool cheaply)
            if (gap == type(uint24).max) fee = c.maxFee;
            // pool above the reference (token0 too dear): selling token0 into the pool (zeroForOne) closes the gap
            else if (gap > c.driftTolerance && poolAbove == params.zeroForOne) {
                uint256 d = uint256(gap) + c.driftMargin;
                if (d > fee) fee = d > type(uint24).max ? type(uint24).max : uint24(d);
            }
        }

        if (fee > c.maxFee) fee = c.maxFee;
    }

    /// @notice How far (pips) the pool's price is from the reference, and whether it is above. A reference that
    /// fails or gives nothing counts as the largest gap, so the pool's maximum fee applies until it works again.
    function priceGap(PoolKey calldata key) public view returns (uint24 gap, bool poolAbove) {
        PoolConfig memory c = pools[key.toId()];
        (uint160 sqrtP,,,) = poolManager.getSlot0(key.toId());
        uint256 poolOut = FullMath.mulDiv(FullMath.mulDiv(c.probe0, sqrtP, 1 << 96), sqrtP, 1 << 96);
        uint256 refOut;
        try c.oracle.quote(_erc20(key.currency0), _erc20(key.currency1), c.probe0) returns (uint256 q) {
            refOut = q;
        } catch {}
        if (refOut == 0) return (type(uint24).max, true);
        poolAbove = poolOut > refOut;
        uint256 diff = poolAbove ? poolOut - refOut : refOut - poolOut;
        uint256 g = diff * 1e6 / refOut;
        gap = g > type(uint24).max ? type(uint24).max : uint24(g);
    }

    /// @notice Whether `sender` (or, for a trusted router, the router's caller) swaps at zero fee.
    function isFeeExempt(address sender) public view returns (bool) {
        if (feeExempt[sender]) return true;
        if (trustedRouter[sender]) {
            try IMsgSender(sender).msgSender() returns (address who) {
                return feeExempt[who];
            } catch {}
        }
        return false;
    }

    function _erc20(Currency c) private view returns (address) {
        address a = Currency.unwrap(c);
        return a == address(0) ? wrappedNative : a;
    }

    // ---------------------------------------------------------------------
    // Settings
    // ---------------------------------------------------------------------

    /// @notice Sets a pool's fee settings (before or after it is created). The manager is held to `managerMaxFee`
    /// and to the owner's approved references; the owner to 100%.
    function configurePool(PoolKey calldata key, PoolConfig calldata c) external onlyManagerOrOwner {
        uint24 cap = msg.sender == owner() ? uint24(LPFeeLibrary.MAX_LP_FEE) : managerMaxFee;
        if (c.maxFee == 0 || c.maxFee > cap || c.baseFee > c.maxFee || c.sizeFee > c.maxFee) revert BadFee();
        if (address(c.oracle) != address(0)) {
            if (!approvedOracle[address(c.oracle)]) revert OracleNotApproved(address(c.oracle));
            if (c.probe0 == 0) revert BadFee();
        }
        PoolId id = key.toId();
        bool live = pools[id].live;
        pools[id] = c;
        pools[id].live = live; // only creation sets this
        emit PoolConfigured(id, pools[id]);
    }

    function setFeeExempt(address account, bool exempt) external onlyOwner {
        feeExempt[account] = exempt;
        emit FeeExemptSet(account, exempt);
    }

    function setTrustedRouter(address router, bool trusted) external onlyOwner {
        trustedRouter[router] = trusted;
        emit TrustedRouterSet(router, trusted);
    }

    function approveOracle(address oracle, bool approved) external onlyOwner {
        approvedOracle[oracle] = approved;
        emit OracleApproved(oracle, approved);
    }

    function setManager(address manager_, uint24 managerMaxFee_) external onlyOwner {
        _setManager(manager_, managerMaxFee_);
    }

    function _setManager(address manager_, uint24 managerMaxFee_) private {
        if (managerMaxFee_ > LPFeeLibrary.MAX_LP_FEE) revert BadFee();
        manager = manager_;
        managerMaxFee = managerMaxFee_;
        emit ManagerSet(manager_, managerMaxFee_);
    }
}
