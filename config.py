"""Market registry, OAM endpoints, and canonical IFRS tag mappings."""

from dataclasses import dataclass
from typing import Dict, List


@dataclass(frozen=True)
class MarketConfig:
    code: str
    name: str
    exchange: str
    currency: str
    oam_name: str
    oam_url: str
    filings_xbrl_country: str
    notes: str


PHASE1_MARKETS: Dict[str, MarketConfig] = {
    "PT": MarketConfig(
        code="PT",
        name="Portugal",
        exchange="Euronext Lisbon",
        currency="EUR",
        oam_name="CMVM",
        oam_url="https://www.cmvm.pt",
        filings_xbrl_country="PT",
        notes="Statutory regulator OAM; clean ESEF iXBRL filings.",
    ),
    "BE": MarketConfig(
        code="BE",
        name="Belgium",
        exchange="Euronext Brussels",
        currency="EUR",
        oam_name="FSMA / NBB CBSO",
        oam_url="https://www.nbb.be/en/central-balance-sheet-office/consultation/web-services/authentic-archive-data",
        filings_xbrl_country="BE",
        notes="NBB provides daily ZIP archives of XBRL and JSON filings.",
    ),
    "BG": MarketConfig(
        code="BG",
        name="Bulgaria",
        exchange="Bulgarian Stock Exchange (BSE Sofia)",
        currency="EUR",
        oam_name="FSC Public Register",
        oam_url="https://eis.fsc.bg",
        filings_xbrl_country="BG",
        notes="Use FSC statutory register; avoid commercial X3News/EQS scraping. Historical BGN converts at 1.95583.",
    ),
    "RO": MarketConfig(
        code="RO",
        name="Romania",
        exchange="Bucharest Stock Exchange (BVB)",
        currency="RON",
        oam_name="ASF OAM",
        oam_url="https://oam.asfromania.ro",
        filings_xbrl_country="RO",
        notes="Pull from ASF OAM only; bvb.ro terms prohibit automated scraping.",
    ),
    "HR": MarketConfig(
        code="HR",
        name="Croatia",
        exchange="Zagreb Stock Exchange (ZSE)",
        currency="EUR",
        oam_name="HANFA",
        oam_url="https://www.hanfa.hr",
        filings_xbrl_country="HR",
        notes="Eurozone since 2023; regulator-operated OAM.",
    ),
}

# Fixed legacy conversion pegs
FIXED_FX_TO_EUR: Dict[str, float] = {
    "EUR": 1.0,
    "BGN": 1.95583,
    "HRK": 7.53450,
}

# Canonical Screener line item -> ordered list of standard IFRS XBRL concept names
IFRS_TAG_MAP: Dict[str, List[str]] = {
    "revenue": [
        "ifrs-full:Revenue",
        "ifrs-full:RevenueFromContractsWithCustomers",
        "ifrs-full:InterestRevenueCalculatedUsingEffectiveInterestMethod",
    ],
    "operating_profit": [
        "ifrs-full:ProfitLossFromOperatingActivities",
    ],
    "depreciation": [
        "ifrs-full:DepreciationAndAmortisationExpense",
        "ifrs-full:DepreciationExpense",
    ],
    "interest_expense": [
        "ifrs-full:FinanceCosts",
    ],
    "pbt": [
        "ifrs-full:ProfitLossBeforeTax",
    ],
    "tax_expense": [
        "ifrs-full:IncomeTaxExpenseContinuingOperations",
        "ifrs-full:IncomeTaxExpense",
    ],
    "continuing_profit": [
        "ifrs-full:ProfitLossFromContinuingOperations",
    ],
    "discontinued_operations": [
        "ifrs-full:ProfitLossFromDiscontinuedOperations",
    ],
    "net_profit": [
        "ifrs-full:ProfitLoss",
        "ifrs-full:ProfitLossAttributableToOwnersOfParent",
    ],
    "eps": [
        "ifrs-full:BasicEarningsLossPerShare",
        "ifrs-full:DilutedEarningsLossPerShare",
    ],
    "total_assets": [
        "ifrs-full:Assets",
    ],
    "equity": [
        "ifrs-full:Equity",
        "ifrs-full:EquityAttributableToOwnersOfParent",
    ],
    "net_profit_owners": [
        "ifrs-full:ProfitLossAttributableToOwnersOfParent",
    ],
    "noncontrolling_profit": [
        "ifrs-full:ProfitLossAttributableToNoncontrollingInterests",
    ],
    "equity_owners": [
        "ifrs-full:EquityAttributableToOwnersOfParent",
    ],
    "noncontrolling_equity": [
        "ifrs-full:NoncontrollingInterests",
    ],
    "total_liabilities": [
        "ifrs-full:Liabilities",
    ],
    "noncurrent_liabilities": [
        "ifrs-full:NoncurrentLiabilities",
    ],
    "current_liabilities": [
        "ifrs-full:CurrentLiabilities",
    ],
    "noncurrent_borrowings": [
        "ifrs-full:NoncurrentBorrowings",
        "ifrs-full:NoncurrentPortionOfNoncurrentBorrowings",
    ],
    "current_borrowings": [
        "ifrs-full:CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
        "ifrs-full:CurrentBorrowings",
    ],
    "lease_liabilities": [
        "ifrs-full:LeaseLiabilities",
        "ifrs-full:NoncurrentLeaseLiabilities",
    ],
    "borrowings": [
        "ifrs-full:Borrowings",
        "ifrs-full:NoncurrentBorrowings",
        "ifrs-full:CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
        "ifrs-full:DebtSecuritiesIssued",
    ],
    "cash": [
        "ifrs-full:CashAndCashEquivalents",
    ],
    "cfo": [
        "ifrs-full:CashFlowsFromUsedInOperatingActivities",
    ],
    "capex": [
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        "ifrs-full:PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
    ],
}

FILINGS_XBRL_API = "https://filings.xbrl.org/api/filings"
