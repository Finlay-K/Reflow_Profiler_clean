"""Run supplier and database lookups in parallel, then reconcile and score the results."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from typing import TypedDict
from .weighting_agent import recommend
from ..components import lookup_components, extract_component_reflow
from ..aggregation import aggregate, preview_candidates

try:
    from langgraph.graph import StateGraph, START, END
    LANGGRAPH_AVAILABLE=True
except ImportError:
    LANGGRAPH_AVAILABLE=False

class WorkflowState(TypedDict, total=False):
    supplier_results: dict
    pdf_candidates: dict
    knowledge_records: dict
    conflicts: list
    accepted_records: dict
    decision: dict


def run_workflow(bom,pcb,library,api_key='',extract_pdfs=False,*,on_progress=None,focus=None):
    """Only reviewed database records contribute to the recommendation."""
    def supplier_node(_):
        results=lookup_components(bom,api_key,on_progress=on_progress)
        pdfs=extract_component_reflow(results) if api_key and extract_pdfs else {}
        return {'supplier_results':results,'pdf_candidates':pdfs}

    def knowledge_node(_):
        mpns={r.mpn.strip().upper() for r in bom if r.mpn.strip()}
        return {'knowledge_records':library.load_reviewed(mpns)}

    def reconcile_node(st):
        stored=st.get('knowledge_records',{})
        results=st.get('supplier_results',{})
        conflicts=[]
        for mpn,record in stored.items():
            supplier=results.get(mpn,{})
            supplied=supplier.get('manufacturer_part_number') or supplier.get('mpn') or ''
            if supplied and supplier.get('status')=='candidate_review':
                conflicts.append({'mpn':mpn,'reason':'Supplier part-number variant requires review; SQLite record preserved'})
        return {'accepted_records':stored,'conflicts':conflicts}

    def weighting_node(st):
        reviewed=st.get('accepted_records',{})
        overview=aggregate(bom,reviewed,pcb) if reviewed else None
        candidate=preview_candidates(pcb,overview)
        return {'decision':recommend(pcb,overview,candidate,bom,reviewed,focus=focus)}

    if LANGGRAPH_AVAILABLE:
        g=StateGraph(WorkflowState)
        g.add_node('supplier_research',supplier_node)
        g.add_node('sqlite_knowledge',knowledge_node)
        g.add_node('reconcile',reconcile_node)
        g.add_node('profile_weighting',weighting_node)
        g.add_edge(START,'supplier_research')
        g.add_edge(START,'sqlite_knowledge')
        g.add_edge(['supplier_research','sqlite_knowledge'],'reconcile')
        g.add_edge('reconcile','profile_weighting')
        g.add_edge('profile_weighting',END)
        result=g.compile().invoke({})
        backend='langgraph'
    else:
        # Record the backend used for this run.
        with ThreadPoolExecutor(max_workers=2,thread_name_prefix='reflow-agent') as pool:
            a=pool.submit(supplier_node,{})
            b=pool.submit(knowledge_node,{})
            supplier_data=a.result()
            knowledge_data=b.result()
        result={**supplier_data,**knowledge_data}
        result.update(reconcile_node(result))
        result.update(weighting_node(result))
        backend='stdlib_fallback'
    result['backend']=backend
    return result


def run_weighting_recalibration(pcb, bom, reviewed, focus=None):
    """Repeat the weighting step without making another supplier request."""
    def weighting_node(_):
        overview=aggregate(bom,reviewed,pcb) if reviewed else None
        candidate=preview_candidates(pcb,overview)
        return {'decision':recommend(pcb,overview,candidate,bom,reviewed,focus=focus)}
    if LANGGRAPH_AVAILABLE:
        graph=StateGraph(WorkflowState)
        graph.add_node('recalibrate_weighting',weighting_node)
        graph.add_edge(START,'recalibrate_weighting')
        graph.add_edge('recalibrate_weighting',END)
        return graph.compile().invoke({})['decision'],'langgraph'
    return weighting_node({})['decision'],'stdlib_fallback'
