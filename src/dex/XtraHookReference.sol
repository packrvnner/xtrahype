// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {FullMath} from "v4-core/src/libraries/FullMath.sol";
import {TickMath} from "v4-core/src/libraries/TickMath.sol";
import {IPriceOracle} from "../interfaces/IPriceOracle.sol";

/// @notice A Uniswap v3-style pool's own price history (Uniswap v3, Aerodrome Slipstream, Ramses CL): written by the
/// pool on every swap, so it needs nobody to keep it up.
interface IObservablePool {
    function observe(uint32[] calldata secondsAgos)
        external
        view
        returns (int56[] memory tickCumulatives, uint160[] memory secondsPerLiquidityCumulativeX128s);
    function token0() external view returns (address);
    function token1() external view returns (address);
}

/// @title XtraHookReference
/// @notice The reference price for XtraHook pools: the time-weighted average price of a deep outside pool over `span`
/// seconds (the pool's own history, written by every swap there, so it stays current with no keeper, no messages and
/// no fees), held within `boundBps` of a second source (Hyperliquid's own HYPE price, XlpHlFeed) whenever that one
/// answers. When the average cannot be read, the second source alone is used; when neither answers, `quote` reverts
/// (the hook then charges its maximum fee).
///
/// Prices are mid prices (no pool fee taken off), so a pool at the market reads as no gap.
///
/// The owner (the owner wallet) can change the pool, the span, the second source and the band, at once. No one else
/// can change anything. Unaudited.
contract XtraHookReference is IPriceOracle, Ownable2Step {
    uint16 private constant BPS = 10_000;

    IObservablePool public pool;
    address public token0;
    address public token1;
    uint32 public span;
    IPriceOracle public bound;
    uint16 public boundBps;

    event SourceSet(address pool, uint32 span);
    event BoundSet(address bound, uint16 boundBps);

    error BadSetting();
    error BadToken();
    error NoPrice();
    error CannotRenounce();

    constructor(address owner_, IObservablePool pool_, uint32 span_, IPriceOracle bound_, uint16 boundBps_)
        Ownable(owner_)
    {
        _setSource(pool_, span_);
        _setBound(bound_, boundBps_);
    }

    /// @notice `amountIn` of `tokenIn` in `tokenOut` at the reference price (both must be the pool's tokens).
    function quote(address tokenIn, address tokenOut, uint256 amountIn) external view returns (uint256) {
        if (!((tokenIn == token0 && tokenOut == token1) || (tokenIn == token1 && tokenOut == token0))) revert BadToken();
        (bool okAvg, uint256 avg) = averageQuote(tokenIn, amountIn);
        (bool okBound, uint256 b) = boundQuote(tokenIn, tokenOut, amountIn);
        if (okAvg && okBound) {
            uint256 lo = b * (BPS - boundBps) / BPS;
            uint256 hi = b * (BPS + boundBps) / BPS;
            return avg < lo ? lo : avg > hi ? hi : avg;
        }
        if (okAvg) return avg;
        if (okBound) return b;
        revert NoPrice();
    }

    /// @notice The pool's average over `span` seconds alone, `amountIn` of `tokenIn` (one of the pool's tokens) in the
    /// other (false if it cannot be read).
    function averageQuote(address tokenIn, uint256 amountIn) public view returns (bool, uint256) {
        if (amountIn > type(uint128).max || address(pool).code.length == 0) return (false, 0);
        (bool ok, int24 tick) = averageTick();
        if (!ok) return (false, 0);
        uint256 out = quoteAtTick(tick, amountIn, tokenIn == token0);
        return (out != 0, out);
    }

    /// @notice The pool's average tick over `span` seconds (token1 per token0), false if it cannot be read.
    function averageTick() public view returns (bool, int24) {
        uint32[] memory ago = new uint32[](2);
        ago[0] = span;
        try pool.observe(ago) returns (int56[] memory cum, uint160[] memory) {
            if (cum.length != 2) return (false, 0);
            int56 delta = cum[1] - cum[0];
            int56 s = int56(uint56(span));
            int56 t = delta / s;
            if (delta < 0 && delta % s != 0) --t; // toward negative infinity
            if (t < TickMath.MIN_TICK || t > TickMath.MAX_TICK) return (false, 0);
            return (true, int24(t));
        } catch {
            return (false, 0);
        }
    }

    /// @notice The second source's answer alone (false if it does not answer, e.g. Hyperliquid's price is stale).
    function boundQuote(address tokenIn, address tokenOut, uint256 amountIn) public view returns (bool, uint256) {
        if (address(bound).code.length == 0) return (false, 0);
        try bound.quote(tokenIn, tokenOut, amountIn) returns (uint256 q) {
            return (q != 0, q);
        } catch {
            return (false, 0);
        }
    }

    /// @notice `amount` of the base token at `tick` (price = 1.0001^tick, token1 per token0).
    function quoteAtTick(int24 tick, uint256 amount, bool baseIsToken0) public pure returns (uint256) {
        uint160 sqrtPriceX96 = TickMath.getSqrtPriceAtTick(tick);
        if (sqrtPriceX96 <= type(uint128).max) {
            uint256 ratioX192 = uint256(sqrtPriceX96) * sqrtPriceX96;
            return baseIsToken0 ? FullMath.mulDiv(ratioX192, amount, 1 << 192) : FullMath.mulDiv(1 << 192, amount, ratioX192);
        }
        uint256 ratioX128 = FullMath.mulDiv(sqrtPriceX96, sqrtPriceX96, 1 << 64);
        return baseIsToken0 ? FullMath.mulDiv(ratioX128, amount, 1 << 128) : FullMath.mulDiv(1 << 128, amount, ratioX128);
    }

    // ---- owner

    /// @notice The pool to average and the span (1 minute to 1 day). The pool's tokens become the tokens quoted.
    function setSource(IObservablePool pool_, uint32 span_) external onlyOwner {
        _setSource(pool_, span_);
    }

    /// @notice The second source and the band around it (0 = use it exactly whenever it answers; at most 100%; source
    /// zero = none).
    function setBound(IPriceOracle bound_, uint16 boundBps_) external onlyOwner {
        _setBound(bound_, boundBps_);
    }

    /// @notice Disabled: the reference always keeps an owner who can change it.
    function renounceOwnership() public pure override {
        revert CannotRenounce();
    }

    function _setSource(IObservablePool pool_, uint32 span_) private {
        if (span_ < 60 || span_ > 1 days) revert BadSetting();
        pool = pool_;
        token0 = pool_.token0();
        token1 = pool_.token1();
        span = span_;
        emit SourceSet(address(pool_), span_);
    }

    function _setBound(IPriceOracle bound_, uint16 boundBps_) private {
        if (boundBps_ > BPS) revert BadSetting();
        bound = bound_;
        boundBps = boundBps_;
        emit BoundSet(address(bound_), boundBps_);
    }
}
