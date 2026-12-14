from app.adapters import AdapterRegistry
from app.entities.agent_ent import Agent, AgentEntityClass
from app.entities.call_ent import CallEntityClass
from app.entities.chat_ent import ChatEntityClass
from app.entities.compaction_ent import CompactionEntityClass
from app.entities.connection_ent import Connection, ConnectionEntityClass
from app.entities.conversation_ent import ConversationEntityClass
from app.entities.conversation_store import ConversationStoreClass, LogEntry
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.events_ent import EventsEntityClass
from app.entities.gateway_ent import GatewayEntityClass
from app.entities.gem_ent import GemConfig, GemEntityClass
from app.entities.gem_log import LogEntityClass
from app.entities.mcp_events_ent import McpEventsEntityClass
from app.entities.providers_ent import ProviderEntityClass
from app.entities.voice_ent import VoiceEntityClass
from app.entities.watch_ent import Watch, WatchEntityClass
from app.entities.worker_ent import WorkerEntityClass


class EntitiesRegistry:
    @classmethod
    async def initialize(cls, adapter: AdapterRegistry) -> None:
        """Initialize application entities."""
        # The gem list is shown in the order the gems were made.
        await adapter.DocDB.create_index(GemConfig, [("created_at", 1)], name="gems_created")
        # A gem's workers are listed, the newest first.
        await adapter.DocDB.create_index(
            GemConfig, [("boss", 1), ("created_at", -1)], name="gems_workers"
        )
        # A gem's log is read in order, whole or in pages, and no two entries share a
        # number. What the gem remembers is read from it by kind, in that same order.
        await adapter.DocDB.create_index(
            LogEntry,
            [("gem_id", 1), ("seq", 1)],
            unique=True,
            name="gem_log_in_order",
            only={"seq": {"$type": "number"}},
        )
        # An event delivered again is known by its watch and its own id (see `events_ent.py`).
        await adapter.DocDB.create_index(
            LogEntry,
            [("gem_id", 1), ("data.watch_id", 1), ("data.event_id", 1)],
            name="gem_log_events_came",
            only={"kind": "event.came"},
        )
        # A connection's key starts its tools' names, so no two may share one.
        await adapter.DocDB.create_index(
            Connection, [("key", 1)], unique=True, name="connections_key"
        )
        # A request to the gateway finds its agent by the hash of the token it brings.
        await adapter.DocDB.create_index(
            Agent, [("token_hash", 1)], unique=True, name="agents_token_hash"
        )
        # A post to a webhook finds its watch by the token in its address. Timers have none.
        await adapter.DocDB.create_index(
            Watch,
            [("token", 1)],
            unique=True,
            name="watches_token",
            only={"token": {"$type": "string"}},
        )
        # A gem's watches are listed, the newest first.
        await adapter.DocDB.create_index(
            Watch, [("gem_id", 1), ("created_at", -1)], name="watches_of_gem"
        )
        cls.Gems = GemEntityClass(docdb=adapter.DocDB)
        cls.Darbar = DarbarEntityClass(docdb=adapter.DocDB)
        cls.Providers = ProviderEntityClass(
            docdb=adapter.DocDB, openai=adapter.OpenAI, proxy=adapter.CLIProxy
        )
        await cls.Providers.restore()
        cls.ConversationStore = ConversationStoreClass(docdb=adapter.DocDB)
        cls.Log = LogEntityClass(cls.ConversationStore)
        cls.Conversations = ConversationEntityClass(
            gems=cls.Gems, store=cls.ConversationStore, log=cls.Log
        )
        # Where the events a gem watches for come in. Chat tells them, through the
        # conversations, so it may come after.
        cls.Events = EventsEntityClass(
            gems=cls.Gems, conversations=cls.Conversations, store=cls.ConversationStore
        )
        # The programs outside Cortex that may use the gateway.
        cls.Agents = AgentEntityClass(docdb=adapter.DocDB)
        # A sign-in is told to the gems whose calls it refused, as an event.
        cls.Connections = ConnectionEntityClass(
            docdb=adapter.DocDB,
            mcp=adapter.Mcp,
            gems=cls.Gems,
            agents=cls.Agents,
            events=cls.Events,
        )
        # A deleted agent is named by no connection.
        cls.Agents.when_deleted(cls.Connections.forget_agent)
        # What the MCP gateway answers the agents with.
        cls.Gateway = GatewayEntityClass(
            agents=cls.Agents, connections=cls.Connections, server=adapter.McpGateway
        )
        # A gem's workers. Their answers come in through the same sink as events, and
        # chat runs their tasks, so it comes after.
        cls.Workers = WorkerEntityClass(
            gems=cls.Gems,
            conversations=cls.Conversations,
            store=cls.ConversationStore,
            sink=cls.Events,
        )
        # Run from the app's start (`start`) until it stops (`close`).
        cls.Watches = WatchEntityClass(
            docdb=adapter.DocDB,
            gems=cls.Gems,
            log=cls.Log,
            sink=cls.Events,
            mcp_events=McpEventsEntityClass(
                docdb=adapter.DocDB, mcp=adapter.Mcp, connections=cls.Connections
            ),
        )
        cls.Chat = ChatEntityClass(
            gems=cls.Gems,
            darbar=cls.Darbar,
            conversations=cls.Conversations,
            openai=adapter.OpenAI,
            anthropic=adapter.Anthropic,
            subq=adapter.SubQ,
            vercel=adapter.Vercel,
            search=adapter.Parallel,
            connections=cls.Connections,
            watches=cls.Watches,
            workers=cls.Workers,
            providers=cls.Providers,
        )
        # A gem's conversation is compacted as a reply in writing would be sent it. A
        # worker is compacted here before a task, when it is to be.
        cls.Compaction = CompactionEntityClass(
            gems=cls.Gems,
            darbar=cls.Darbar,
            store=cls.ConversationStore,
            conversations=cls.Conversations,
            chat=cls.Chat,
            workers=cls.Workers,
        )
        cls.Voice = VoiceEntityClass(
            stt=adapter.CartesiaSTT,
            tts=adapter.CartesiaTTS,
            openai=adapter.OpenAI,
            anthropic=adapter.Anthropic,
            subq=adapter.SubQ,
            vercel=adapter.Vercel,
            search=adapter.Parallel,
            providers=cls.Providers,
        )
        cls.Call = CallEntityClass(
            gems=cls.Gems,
            darbar=cls.Darbar,
            voice=cls.Voice,
            conversations=cls.Conversations,
            connections=cls.Connections,
            watches=cls.Watches,
            workers=cls.Workers,
        )
        # A reset gem forgets what its watches were for, so they end with the reset.
        cls.Conversations.when_reset(cls.Watches.end_for)

    @classmethod
    async def resume(cls) -> None:
        """Take up what was left waiting when the app last stopped: a gem's events, and
        the tasks of its workers that a restart lost, which it is told of."""
        await cls.Events.resume()
        await cls.Workers.resume()


__all__ = ["EntitiesRegistry"]
