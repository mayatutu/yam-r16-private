"""Read capture quality separately from evaluation/scoring completion."""
import json
from pathlib import Path


def capture_quality(folder):
    folder=Path(folder)
    context=folder/'recording-context.json'
    if not context.exists():return None
    try:
        if not json.loads(context.read_text()).get('roboeval_required'):return None
        status=json.loads((folder/'roboeval/meta/roboeval/status.json').read_text())
        if status.get('completion_scope') == 'raw_capture_integrity':
            report_path=folder/'continuity-quality.json'
            report=json.loads(report_path.read_text()) if report_path.exists() else {}
            complete=status.get('complete') is True and not status.get('error') and report.get('complete') is True
            return dict(complete=complete, counts=status.get('counts',{}), timing=report,
                message=('采集完整，视频连续性通过；仍需导出回读验收。' if report.get('version',2)>=3 else
                         '采集完整，训练区间时效通过；仍需导出回读验收。') if complete else
                        ('原始采集失败：'+str(status['error']) if status.get('error') else
                         '训练区间时效：'+str(report.get('error','尚未完成独立校验，不能判定合格。'))))
        complete=status.get('complete') is True and not status.get('quality_issues') and not status.get('error')
        return dict(complete=complete,counts=status.get('counts',{}),
            message='原始记录完成，仍需导出回读验收。' if complete else
                    '增强数据未通过连续性检查；原始记录已保留，不能作为合格包导出。')
    except (OSError,ValueError):
        return dict(complete=False,counts={},message='增强记录状态缺失或不可读取，不能判定数据合格。')
