export interface SearchSuggestion {
  ticker: string
  name: string
  exchange: string
}

export interface QuoteResponse {
  ticker: string
  name: string
  exchange: string
  currency: string
  current_price: number
  change: number
  change_pct: number
  volume: number
  avg_volume: number
  market_status: string
}

export interface FundamentalsResponse {
  ticker: string
  pe_ratio: number | null
  eps: number | null
  market_cap: number | null
  dividend_yield: number | null
  price_to_book: number | null
  debt_to_equity: number | null
  roe: number | null
  beta: number | null
  week_52_high: number | null
  week_52_low: number | null
  sector: string | null
  industry: string | null
  description: string | null
}

export interface FinancialPeriod {
  period: string
  revenue: number
  net_income: number
  gross_profit: number
}

export interface FinancialsResponse {
  ticker: string
  annual: FinancialPeriod[]
  quarterly: FinancialPeriod[]
}

export interface PriceLevel {
  price: number
  strength: 'strong' | 'moderate' | 'weak'
  type: 'support' | 'resistance'
}

export interface TechnicalResponse {
  ticker: string
  current_price: number
  price_history: {
    date: string; open: number; high: number; low: number; close: number; volume: number
    ma20: number | null; ma50: number | null; ma200: number | null
    bb_upper: number | null; bb_lower: number | null; bb_mid: number | null
    supertrend: number | null; st_bull: boolean
    macd: number; macd_signal: number | null; macd_hist: number | null
    rsi: number | null; atr: number | null
  }[]
  support_levels: PriceLevel[]
  resistance_levels: PriceLevel[]
  ma20: number | null
  ma50: number | null
  ma200: number | null
  ma_trend: 'bullish' | 'bearish' | 'neutral'
  rsi: number
  rsi_signal: string
  macd: number | null
  macd_signal: number | null
  macd_hist: number | null
  bb_upper: number | null
  bb_middle: number | null
  bb_lower: number | null
  bb_width: number | null
  supertrend: number | null
  supertrend_signal: 'bullish' | 'bearish' | null
  atr: number | null
  fib_levels: Record<string, number>
  zscore: number | null
  confidence_score: number
  confidence_label: string
}

export interface TrendSignal {
  indicator: string
  value: number | string
  signal: 'bullish' | 'bearish' | 'neutral'
  timeframe: 'short' | 'long'
}

export interface TrendResponse {
  ticker: string
  short_term_bias: 'bullish' | 'bearish' | 'neutral'
  long_term_bias: 'bullish' | 'bearish' | 'neutral'
  signals: TrendSignal[]
  price_history: { date: string; close: number; sma_20: number | null; sma_50: number | null; sma_200: number | null }[]
}

export interface SimilarStock {
  ticker: string
  name: string
  sector: string
  market_cap: number
  pe_ratio: number | null
  price_change_1y: number | null
  similarity_score: number
}

export interface ScreenerResponse {
  ticker: string
  similar: SimilarStock[]
}

export interface SWOTInsights {
  strengths: string[]
  weaknesses: string[]
  opportunities: string[]
  threats: string[]
  summary: string
  generated_at: string
}

export interface InsightsResponse {
  ticker: string
  insights: SWOTInsights
}

export interface ValuationResponse {
  ticker: string
  sector: string | null
  pe_ratio: number | null
  pb_ratio: number | null
  eps: number | null
  forward_pe: number | null
  peg_ratio: number | null
  ev_to_ebitda: number | null
  sector_pe: number | null
  sector_pb: number | null
  dcf_fair_value: number | null
  margin_of_safety_pct: number | null
  verdict: 'Undervalued' | 'Fairly Valued' | 'Overvalued' | 'Insufficient Data'
  verdict_reason: string
  bid_ask_spread_pct: number | null
  volume_vs_avg: number | null
  day_range_position: number | null
  week52_range_position: number | null
  short_ratio: number | null
  shares_short_pct: number | null
}

export interface CashFlowPeriod {
  period: string
  operating_cash_flow: number
  free_cash_flow: number
  net_income: number
  capex: number
}

export interface CashFlowMetrics {
  roe: number | null
  roi: number | null
  net_profit_margin: number | null
  operating_margin: number | null
  gross_margin: number | null
  debt_to_equity: number | null
  current_ratio: number | null
  interest_coverage: number | null
}

export interface CashFlowResponse {
  ticker: string
  annual: CashFlowPeriod[]
  quarterly: CashFlowPeriod[]
  metrics: CashFlowMetrics
}

export interface MASignal {
  label: string
  value: string
  signal: 'bullish' | 'bearish' | 'neutral'
}

export interface ChartPattern {
  name: string
  detected: boolean
  description: string
  implication: 'bullish' | 'bearish' | 'neutral'
}

export interface RecommendationResponse {
  ticker: string
  recommendation: 'Strong Buy' | 'Buy' | 'Hold' | 'Sell' | 'Strong Sell'
  confidence_pct: number
  composite_score: number
  trend_score: number
  momentum_score: number
  volume_score: number
  pattern_score: number
  ma_signals: MASignal[]
  patterns: ChartPattern[]
  rsi: number
  rsi_signal: string
  macd_signal: string
  volume_vs_avg: number
  summary: string
  price_history: { date: string; close: number; volume: number; ma20: number | null; ma50: number | null; ma200: number | null }[]
}

export interface HolderEntry {
  name: string
  pct_held: number | null
  shares: number | null
  value: number | null
}

export interface HoldingsResponse {
  ticker: string
  pct_institutional: number | null
  pct_insider: number | null
  pct_retail: number | null
  top_institutions: HolderEntry[]
  top_mutual_funds: HolderEntry[]
  inst_trend: string
  holding_summary: string
}

export interface BTSTSignal {
  factor: string
  value: string
  score: number
  weight: number
  note: string
}

export interface BTSTResponse {
  ticker: string
  verdict: 'Strong BTST' | 'BTST Possible' | 'Avoid' | 'Strong Avoid'
  confidence_pct: number
  composite_score: number
  entry_price: number
  target_price: number
  stop_loss: number
  risk_reward: number
  expected_gap_pct: number | null
  signals: BTSTSignal[]
  summary: string
  price_history_5d: { date: string; open: number; high: number; low: number; close: number; volume: number }[]
  generated_at: string
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface ChatRequest {
  question: string
  messages: ChatMessage[]
  strategies?: string   // user's saved strategy summaries for context
}

export interface ChatResponse {
  answer: string
  ticker: string
  generated_at: string
}

// ── Pine Script Strategies ────────────────────────────────────────────────────

export interface ConditionRule {
  indicator: string
  operator: string
  value: number | string
}

export interface PineStrategy {
  id: string
  name: string
  description: string
  script: string
  conditions: ConditionRule[]
  is_builtin: boolean
  created_at: string
  updated_at: string
}

export interface PineStrategyIn {
  name: string
  description: string
  script: string
  conditions: ConditionRule[]
}

export interface StrategyRuleResult {
  indicator: string
  label:    string
  actual:   number | string | null
  operator: string
  threshold: number | string
  passed:   boolean
}

export interface StrategyEvalResult {
  ticker:  string
  passed:  boolean
  results: StrategyRuleResult[]
  context: Record<string, number | string | null>
}

export interface StrategyScanRow {
  ticker:       string
  sector?:      string | null
  passed:       boolean
  passed_count: number
  total:        number
  summary: {
    price:         number | null
    rsi:           number | null
    price_vs_ma50: number | null
    supertrend:    string | null
    momentum_52w:  number | null
  }
}

export interface StrategyScanResponse {
  scanned: number
  matched: number
  results: StrategyScanRow[]
}

// ── Sectors dashboard ─────────────────────────────────────────────────────────

export interface SectorInfo {
  name:    string
  index:   string | null
  tickers: string[]
}

export interface DailyChange {
  date: string | null
  pct:  number | null
}

export interface SectorStock {
  ticker:      string
  date:        string
  price:       number
  pct_1d:      number | null
  pct_5d:      number | null
  pct_1m:      number | null
  volume:      number
  avg_volume_20d?: number
  volume_ratio?:   number | null
  turnover_1d_cr?: number | null
  flow_1d_cr:  number | null
  flow_5d_cr:  number
}

export interface SectorRow {
  name:           string
  index:          string | null
  index_value:    number | null
  change_1d:      number | null
  change_5d:      number | null
  change_1m:      number | null
  daily_changes:  DailyChange[]
  constituents:   number
  advancers:      number
  decliners:      number
  volume_1d?:     number
  turnover_1d_cr?: number | null
  volume_ratio?:   number | null
  most_active?:    { ticker: string; turnover_1d_cr: number | null; volume_ratio: number | null; pct_1d: number | null } | null
  flow_1d_cr:     number
  flow_5d_cr:     number
  top_gainer:     { ticker: string; pct_1d: number } | null
  top_loser:      { ticker: string; pct_1d: number } | null
  stocks:         SectorStock[]
}

export interface SectorsOverview {
  as_of:              string | null
  benchmark: {
    name:             string
    index:            string
    value:            number | null
    change_1d:        number | null
    change_5d:        number | null
    change_1m:        number | null
    daily_changes:    DailyChange[]
  }
  advancers:          number
  decliners:          number
  unchanged:          number
  total_flow_1d_cr:   number
  total_flow_5d_cr:   number
  total_turnover_1d_cr?: number
  scanned:            number
  sectors:            SectorRow[]
}

// ── FnO desk (Kotak Neo) ──────────────────────────────────────────────────────

export interface FnoStatus {
  logged_in:         boolean
  has_key:           boolean
  masked_key:        string | null
  environment:       string
  connected:         boolean
  package_installed: boolean
  index_underlyings: string[]
  stock_underlyings: string[]
}

export interface FnoConfig {
  logged_in:   boolean
  has_key:     boolean
  masked_key:  string | null
  environment: string
  updated_at:  string | null
}

export interface FnoOptionSide {
  symbol:      string
  ltp:         number | null
  prev_close:  number | null
  volume:      number
  oi:          number
  oi_change:   number
  moneyness:   string | null
}

export interface FnoStrikeRow {
  strike: number
  ce: FnoOptionSide | null
  pe: FnoOptionSide | null
}

export interface FnoChain {
  underlying: string
  expiry:     string | null
  source:     string
  lot_size:   number | null
  spot_est:   number | null
  strikes:    FnoStrikeRow[]
}

export interface FnoLevel { strike: number; oi: number }

export interface FnoAnalysis {
  pcr_oi:              number | null
  total_ce_oi:         number
  total_pe_oi:         number
  total_ce_oi_change:  number
  total_pe_oi_change:  number
  max_pain:            number | null
  atm:                 number | null
  supports:            FnoLevel[]
  resistances:         FnoLevel[]
  call_buildup:        string | null
  put_buildup:         string | null
  buildup_bias:        number
  sentiment:           string
  sentiment_score:     number
  notes:               string[]
  strikes_analysed:    number
}

export interface FnoAnalysisResponse extends FnoAnalysis {
  underlying: string
  expiry:     string | null
  lot_size:   number | null
  spot_est:   number | null
  strikes:    FnoStrikeRow[]
}

export interface FnoTrade {
  action:       string          // BUY | SELL
  option:       string          // CE | PE
  strike:       number | string
  rationale:    string
  risk:         string
  invalidation: string
  target:       string
  horizon:      string
}

export interface FnoSuggestion {
  underlying:      string
  expiry:          string | null
  spot_est:        number | null
  lot_size:        number | null
  sentiment:       string
  sentiment_score: number
  bias:            string
  confidence_pct:  number
  trades:          FnoTrade[]
  summary:         string
  provider:        string
  generated_at:    string
}

// ── FnO strategy finder ──────────────────────────────────────────────────────

export interface FnoStrategyLeg {
  action: string          // BUY | SELL
  option: string          // CE | PE
  strike: number
  ltp:    number | null
}

export interface FnoStrategy {
  name:              string
  view:              string
  risk_level:        string   // defined | unlimited
  legs:              FnoStrategyLeg[]
  net_points:        number | null
  max_profit_points: number | null
  max_loss_points:   number | null   // null = unlimited
  breakeven:         number | null
  breakevens?:       number[]
  net_rupees?:       number | null
  max_profit_rupees?: number | null
  max_loss_rupees?:  number | null
  rationale:         string
  risk:              string
}

export interface FnoFinderRow {
  underlying:      string
  expiry?:         string | null
  spot?:           number | null
  spot_est?:       number | null
  lot_size?:       number | null
  sentiment?:      string
  sentiment_score?: number
  pcr_oi?:         number | null
  max_pain?:       number | null
  strategy?:       FnoStrategy | null
  note?:           string
  error?:          string
}

export interface FnoFinderResponse {
  results:      FnoFinderRow[]
  risk_profile: string
  scanned:      number
}

// ── Swing Trade Analyser ──────────────────────────────────────────────────────

export interface SwingFactor {
  factor:  string
  value:   string
  score:   number
  weight:  number
  signal:  'bullish' | 'bearish' | 'neutral'
  note:    string
}

export interface SwingResponse {
  ticker:          string
  name:            string
  verdict:         'Strong Swing Buy' | 'Swing Buy' | 'Neutral' | 'Swing Sell' | 'Strong Swing Sell'
  confidence_pct:  number
  composite_score: number
  entry_price:     number
  target_price:    number
  stop_loss:       number
  risk_reward:     number
  hold_days:       string
  probability_pct: number
  factors:         SwingFactor[]
  why_buy:         string[]
  why_risk:        string[]
  summary:         string
  fib_382:         number | null
  fib_618:         number | null
  week52_high:     number | null
  week52_low:      number | null
  price_history:   { date: string; open: number; high: number; low: number; close: number; volume: number }[]
  generated_at:    string
}


// ── Smart Money Scanner ───────────────────────────────────────────────────────

export interface OrderBlock {
  type:     'bullish' | 'bearish'
  high:     number
  low:      number
  date:     string
  strength: 'strong' | 'moderate'
  tested:   boolean
  fresh:    boolean
}

export interface FVGZone {
  type:    'bullish' | 'bearish'
  top:     number
  bottom:  number
  date:    string
  filled:  boolean
}

export interface LiquiditySweep {
  type:     'buy_side' | 'sell_side'
  level:    number
  date:     string
  reversed: boolean
}

export interface SmartMoneySignal {
  ticker:               string
  name:                 string
  current_price:        number
  change_pct:           number
  volume:               number
  volume_vs_avg_1m:     number
  high_volume_alert:    boolean
  order_blocks:         OrderBlock[]
  fvg_zones:            FVGZone[]
  liquidity_sweeps:     LiquiditySweep[]
  ob_signal:            'buy' | 'sell' | 'neutral'
  ob_alert:             boolean
  fvg_support:          boolean
  sweep_reversal:       boolean
  smart_money_score:    number
  verdict:              'Strong Buy Signal' | 'Buy Signal' | 'Watch' | 'Neutral' | 'Sell Signal'
  summary:              string
}

export interface SmartMoneyScanResponse {
  scanned:      number
  results:      SmartMoneySignal[]
  buy_count:    number
  generated_at: string
}

// ── Stock Summary (quote + fundamentals in one call) ─────────────────────────

export interface StockSummaryResponse {
  quote: QuoteResponse
  fundamentals: FundamentalsResponse
}

// ── Auth ─────────────────────────────────────────────────────────────────────

export interface AuthUser {
  id:         string
  email:      string
  username:   string
  created_at: string
}

export interface TokenResponse {
  access_token: string
  token_type:   string
  expires_in:   number
  user:         AuthUser
}
