import asyncio

from app.adapters.anthropic_adp import AnthropicAdapterClass
from app.adapters.cartesia_stt_adp import CartesiaSTTAdapterClass
from app.adapters.cartesia_tts_adp import CartesiaTTSAdapterClass
from app.adapters.cliproxy_adp import CLIProxyAdapterClass
from app.adapters.docdb_adp import DocDBAdapterClass
from app.adapters.mcp_adp import McpAdapterClass
from app.adapters.mcp_gateway_adp import McpGatewayAdapterClass
from app.adapters.openai_adp import OpenAIAdapterClass
from app.adapters.parallel_adp import ParallelAdapterClass
from app.adapters.subq_adp import SubQAdapterClass
from app.adapters.vercel_adp import VercelAdapterClass


class AdapterRegistry:
    async def initialize(self) -> None:
        self.DocDB = DocDBAdapterClass()
        self.OpenAI = OpenAIAdapterClass()
        self.Anthropic = AnthropicAdapterClass()
        self.SubQ = SubQAdapterClass()
        self.Vercel = VercelAdapterClass()
        self.CartesiaSTT = CartesiaSTTAdapterClass()
        self.CartesiaTTS = CartesiaTTSAdapterClass()
        self.Parallel = ParallelAdapterClass()
        self.Mcp = McpAdapterClass()
        self.McpGateway = McpGatewayAdapterClass()
        self.CLIProxy = CLIProxyAdapterClass()
        await asyncio.gather(
            self.DocDB.initialize(),
            self.OpenAI.initialize(),
            self.Anthropic.initialize(),
            self.SubQ.initialize(),
            self.Vercel.initialize(),
            self.CartesiaSTT.initialize(),
            self.CartesiaTTS.initialize(),
            self.Parallel.initialize(),
            self.Mcp.initialize(),
            self.McpGateway.initialize(),
            self.CLIProxy.initialize(),
        )

    async def close(self) -> None:
        await asyncio.gather(
            self.DocDB.close(),
            self.OpenAI.close(),
            self.Anthropic.close(),
            self.SubQ.close(),
            self.Vercel.close(),
            self.CartesiaSTT.close(),
            self.CartesiaTTS.close(),
            self.Parallel.close(),
            self.Mcp.close(),
            self.McpGateway.close(),
            self.CLIProxy.close(),
        )


__all__ = ["AdapterRegistry"]
