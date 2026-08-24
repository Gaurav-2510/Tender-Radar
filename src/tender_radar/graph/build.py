"""Graph assembly.

Fan-out with ``Send`` gives every source its own isolated fetch/parse/normalize
branch (a broken portal cannot abort the run), and the join at ``persist``
keeps SQLite writes single-threaded.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from . import doc_nodes, nodes
from .state import (
    DocumentOutput,
    DocumentScanState,
    DocumentState,
    ScanState,
    SourceOutput,
    SourceState,
)


def build_source_subgraph():
    graph = StateGraph(SourceState, output_schema=SourceOutput)
    graph.add_node("fetch", nodes.fetch_source)
    graph.add_node("parse", nodes.parse_source)
    graph.add_node("normalize", nodes.normalize_source)
    graph.add_node("enrich", nodes.enrich_source)
    graph.add_node("emit", nodes.emit_result)

    graph.add_edge(START, "fetch")
    graph.add_edge("fetch", "parse")
    graph.add_edge("parse", "normalize")
    graph.add_edge("normalize", "enrich")
    graph.add_edge("enrich", "emit")
    graph.add_edge("emit", END)
    return graph.compile()


def build_scan_graph():
    graph = StateGraph(ScanState)
    graph.add_node("load_sources", nodes.load_sources)
    graph.add_node("scan_source", build_source_subgraph())
    graph.add_node("persist", nodes.persist)
    graph.add_node("report", nodes.report)

    graph.add_edge(START, "load_sources")
    graph.add_conditional_edges("load_sources", nodes.route_sources, ["scan_source", "persist"])
    graph.add_edge("scan_source", "persist")
    graph.add_edge("persist", "report")
    graph.add_edge("report", END)
    return graph.compile()


def build_tender_doc_subgraph():
    graph = StateGraph(DocumentState, output_schema=DocumentOutput)
    graph.add_node("download", doc_nodes.download_docs)
    graph.add_node("extract", doc_nodes.extract_docs)
    graph.add_node("summarize", doc_nodes.summarize_docs)
    graph.add_node("emit", doc_nodes.emit_document_result)

    graph.add_edge(START, "download")
    graph.add_edge("download", "extract")
    graph.add_edge("extract", "summarize")
    graph.add_edge("summarize", "emit")
    graph.add_edge("emit", END)
    return graph.compile()


def build_document_graph():
    """Second graph: heavy document work, run separately from the fast listing scan."""
    graph = StateGraph(DocumentScanState)
    graph.add_node("select_tenders", doc_nodes.select_tenders)
    graph.add_node("process_tender_docs", build_tender_doc_subgraph())
    graph.add_node("persist_documents", doc_nodes.persist_documents)
    graph.add_node("report_documents", doc_nodes.report_documents)

    graph.add_edge(START, "select_tenders")
    graph.add_conditional_edges(
        "select_tenders", doc_nodes.route_targets,
        ["process_tender_docs", "report_documents"],
    )
    graph.add_edge("process_tender_docs", "persist_documents")
    graph.add_edge("persist_documents", "report_documents")
    graph.add_edge("report_documents", END)
    return graph.compile()
