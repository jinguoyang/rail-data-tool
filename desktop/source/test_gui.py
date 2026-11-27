"""End-to-end desktop workflow using small synthetic local files."""
import time
import pyarrow as pa
import pyarrow.parquet as pq
import core
from test_core import packet
from app import App


def test_search_detail_trend_and_mode(tmp_path):
    raw=tmp_path/'input.parquet';pq.write_table(pa.table({'data':[packet(b'\x14'),packet(b'\x0a')]}),raw)
    p=core.default_protocol();p['messages']=[{'frequency':50,'signals':[{'id':'signal','name':'测试','type':'u8','byte_offset':0,'transform_script':'result = String.format("%.1f", value * 0.5);'}]}]
    path=tmp_path/'analysis.railview';core.import_files([raw],'data',p,path)
    app=App();app.load_analysis(path);app.search.set('signal');app.refresh_catalog()
    assert app.catalog.get_children()==('signal',)
    app.catalog.selection_set('signal');app.add_chosen();app.show_packet(1)
    assert app.field_tree.exists('signal') and app.current_vals['signal']['value']==10
    assert 'header' in app.field_tree.item('header:0','tags') and 'signal' in app.field_tree.item('signal','tags')
    assert 'part' not in app.packet_tree['columns']
    app.value_mode.set('raw');app.change_value_mode();assert app.current_vals['signal']['value']==20
    app.tabs.select(app.packet_tab);app.update();assert app.packet_tree.winfo_height()>100
    app.plot();deadline=time.monotonic()+15
    while app.busy and time.monotonic()<deadline:app.update();time.sleep(.02)
    assert not app.busy and app.trace_data
    assert next(iter(app.trace_data.values()))[0][1]==20
    app.value_mode.set('parsed');app.change_value_mode();assert not app.trace_data and app.current_vals['signal']['value']==10
    app.train.set('NO_SUCH_TRAIN');app.apply_filter();assert app.total==0 and app.current_id is None
    app.close_app()
