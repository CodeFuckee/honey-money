"""中证指数官网接口客户端（指数估值数据源，五十六轮）。

接口：GET https://www.csindex.com.cn/csindex-home/perf/index-perf
      ?indexCode=000300&startDate=YYYYMMDD&endDate=YYYYMMDD
免 Cookie 免 ut（浏览器 UA 即可），家宽直连无风控史（2026-12-08 实测）；
单次请求支持超长区间（沪深300 全史 5325 行一次返回）。响应行含节假日
补值行（非交易日重复最近收盘/估值，属官方口径，原样入库不影响
「取 ≤ 净值日最近一条」的对齐语义）；peg 字段（市盈率，整体法）2011-06-28
起才有值，为空的旧行过滤。

失败分类：目标层失败（非 JSON / code!=200 / data 缺失）→ CsindexError，
经 RateLimiter.report 计入通道限速；http 注入供离线测试（httpx.AsyncClient）。
"""

import httpx

from .rate import RateLimiter

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

PERF_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
PE_BEG_DEFAULT = "20050104"   # 沪深300 基日 2005-01-04（官方序列起点）


class CsindexError(Exception):
    """中证指数接口最终失败（目标站返回异常/非预期结构）。"""


class CsindexClient:
    """中证指数官网异步客户端（免 Cookie 直连，注入 http 供离线测试）。"""

    def __init__(self, rate: RateLimiter | None = None,
                 http: httpx.AsyncClient | None = None):
        self._rate = rate
        self._http = http or httpx.AsyncClient(
            timeout=30.0, headers={"User-Agent": UA})

    async def fetch_index_perf(self, index_code: str,
                               beg: str = PE_BEG_DEFAULT,
                               end: str = "20991231") -> list[tuple[str, float]]:
        """指数估值序列 [(YYYYMMDD, 市盈率)] 升序（peg 非空行）。

        beg/end 为 YYYYMMDD 串；空 data 或 code!=200 抛 CsindexError。
        """
        key = self._rate.channel_key(PERF_URL) if self._rate else PERF_URL
        if self._rate:
            await self._rate.acquire(key)
        try:
            resp = await self._http.get(PERF_URL, params={
                "indexCode": index_code, "startDate": beg, "endDate": end})
            body = resp.json()
        except Exception as exc:    # noqa: BLE001 网络层/解析层同路
            if self._rate:
                self._rate.report(key, False)
            raise CsindexError(f"csindex 请求失败: {type(exc).__name__}: "
                               f"{str(exc)[:120]}") from exc
        if not isinstance(body, dict) or str(body.get("code")) != "200" \
                or not isinstance(body.get("data"), list):
            if self._rate:
                self._rate.report(key, False)
            raise CsindexError(f"csindex 响应异常: {str(body)[:120]}")
        rows = []
        for r in body["data"]:
            peg = r.get("peg")
            if r.get("tradeDate") and peg is not None:
                rows.append((str(r["tradeDate"]), float(peg)))
        if self._rate:
            self._rate.report(key, True)
        rows.sort(key=lambda x: x[0])
        return rows

    async def aclose(self) -> None:
        await self._http.aclose()
