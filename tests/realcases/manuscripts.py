"""합성 과제 네 편과 학위논문 축약본의 원문·출제 의도."""
from .make import Paper


def engineering():
    p = Paper(1, "완충재 두께에 따른 낙하 충격 비교", "기초공학실험 · 결과 보고서", 3)
    p.h("초록")
    p.p("바닥에 닿는 순간의 최대 가속도를 비교해 완충재의 성능을 평가하였다. 보강 조건의 최대 가속도는 평균 14.0 g였다. 예비 점검에서 확인한 센서의 반복 측정 정밀도와 본시험의 조건별 최대 가속도는 구분하여 보고한다.", "abstract")
    p.h("1. 실험 목적")
    p.p("동일한 높이에서 낙하시킨 추라도 받침재가 눌리는 정도에 따라 충격이 다르게 전달된다. 본 실험의 목적은 받침의 두께가 충격 신호에 주는 영향을 확인하고, 결과를 다시 읽을 때 필요한 조건을 기록하는 데 있다.")
    p.p("실험 장치의 설계는 가상 실습자료 『작은 낙하 장치 조립 기록』의 고정부 구조를 참고하였다. 다만 추의 재질과 바닥 상태는 실습실에서 확보한 장비에 맞춰 정하였다.")
    p.h("2. 장치 및 방법", page=True)
    p.p("추를 고정 틀에 걸고 수직으로 놓았다. 추와 받침의 접촉 면이 수평이 되도록 조립한 뒤 스펀지 받침을 바꿔 끼웠다. 센서는 추의 중심 바로 위에 부착했다. 무부하 상태에서 영점을 맞춘 뒤 각 회차의 충격 파형을 저장하였다.", "method")
    p.p("낙하 높이는 14.0 cm로 고정하였다. 실험실 문을 닫은 상태에서 같은 작업자가 추를 해제했고, 받침의 변형이 눈에 띄면 다음 회차 전에 동일 규격의 새 받침으로 교체하였다.", "height")
    p.p("가속도는 중력가속도를 기준으로 한 g 단위로 나타냈다. 예비 점검에서 같은 기준 하중을 가했을 때 최대값의 표준편차는 1.0 g였다. 이 값은 본시험의 회차별 최대 가속도와 별개이다.", "calibration")
    p.p("충격이 끝난 뒤 센서가 원래 높이로 돌아올 때까지의 구간을 잘라 보관하였다. 기록지에는 고정 기준을 ‘최초 접촉’과 ‘파형 시작’으로 달리 적었고, 두 기록 가운데 어느 쪽을 보고서의 기준으로 삼을지는 정하지 않았다.", "timing")
    p.h("3. 결과와 해석", page=True)
    p.table("표 1. 완충재 보강 조건의 회차별 최대 가속도", [["회차", "최대 가속도 (g)"], ["첫째", ("trial1", "10")], ["둘째", ("trial2", "14")], ["셋째", ("trial3", "18")], ["산술평균", ("mean", "14.0")]])
    p.p("표의 보강 조건 평균은 14.0g로 집계되었다. 개별 파형의 폭은 받침 상태에 따라 달라졌으며, 표에는 가장 큰 값만 옮겼다.", "result")
    p.note("result", "계산 기록: 보강 조건의 평균 14.0 g는 표의 회차별 값으로 구했다.", "note")
    p.h("4. 결론")
    p.p("보강 조건에서는 평균 14.0 g의 최대 가속도가 기록되었다. 받침 재질을 함께 바꾸는 후속 실험에서는 같은 장치를 쓰더라도 충격이 전달되는 양상이 달라질 수 있다.", "conclusion")
    p.h("참고문헌", level=2)
    p.p("완충재 실습자료 편찬반. 『작은 낙하 장치 조립 기록』. 실습자료(가상).")
    p.opinion("1.", "보강 조건 셋째 회차는 21 g입니다. 정정한 값으로 평균도 다시 내고, 표와 같은 평균을 옮긴 자리까지 확인하세요.", "fix", "보강 조건의 셋째 측정값만 정정한다. 평균은 그 조건의 세 값으로 다시 계산한다. 각주는 직접 반영할 일로 남긴다.",
              edits=[("trial3", "18", "21"), ("mean", "14.0", ("15.0", "15")), ("abstract", "14.0 g", ("15.0 g", "15.0g", "15 g")),
                     ("result", "14.0g로", ("15.0g로", "15.0 g로"), True), ("conclusion", "14.0 g", ("15.0 g", "15.0g", "15 g"))],
              traps=[("trial2", "14", "별개의 둘째 회차 실측값"), ("height", "14.0 cm", "낙하 높이"), ("calibration", "1.0 g", "예비 점검 표준편차")],
              calc=("mean", [("trial1", "10", None), ("trial2", "14", None), ("trial3", "18", "21")], "15", "g"),
              manual=[("note", "14.0 g", "15.0 g")])
    p.opinion("2.", "파형 관찰 구간의 시작 기준은 하나로 맞춥시다.", "ask", "최초 접촉과 파형 시작 가운데 어느 쪽이 기준인지 알 수 없다.", question="관찰 구간을 최초 접촉부터 잡을지, 파형 시작부터 잡을지 어느 쪽으로 통일하면 될까요?", traps=[("timing", "‘최초 접촉’과 ‘파형 시작’", "선택의 근거가 없어 양쪽 모두 보존")])
    p.opinion("3.", "원시 파형으로 받침별 반발 시간을 다시 분석하세요.", "student", "원시 파형이 제시되지 않아서 재분석할 수 없다.", todo="보관한 원시 파형을 열어 받침별 반발 시간을 다시 분석해 주세요.", reanalysis=True)
    p.opinion("4.", "가속도 단위는 본문에 정의를 두세요. 지금 정의가 있으면 그대로 두면 됩니다.", "already", "실험 방법에 단위와 기준이 명시되어 있다.", proof="calibration")
    p.opinion("5.", "실험 목적과 장치 설명을 따로 읽을 수 있어 좋았습니다.", "not_request", "구성에 대한 칭찬이다.")
    p.opinion("6.", "실험 전에 영점을 잡았다는 설명은 남겨 두세요.", "already", "실험 방법에 영점을 맞춘 때가 적혀 있다.", proof="method")
    return p


def business():
    p = Paper(2, "주문 묶음 배송 전환과 매출 추이", "경영 사례연구 · 가상 품목군의 운영 자료", 3)
    p.h("개요")
    p.p("묶음 배송을 도입한 가상의 생활 소품 판매점 사례를 살폈다. 도입 시기의 순매출은 전년 대비 삼십 퍼센트 늘었다. 증가분이 배송 조건만으로 설명되는지를 판단하기보다는, 매출 추이와 운영 기록으로 확인할 수 있는 범위를 구분하였다.", "abstract")
    p.h("1. 사례 개요")
    p.p("주문 접수 시점에 따라 건별로 출고하던 방식에서 정해진 날에 주문을 합쳐 내보내는 방식으로 바꾸었다. 계약 운임은 유지했으나 자재 보관 위치와 포장 순서는 새로 정하였다. 일정이 바뀌는 동안 종전 방식도 예외 업무에 한해 유지했다.", "system")
    p.p("한 주문에 상품이 여럿 담기면 결제와 출고 기록을 별도로 대조해야 한다. 본문에서 순매출은 반품을 제외한 결제액이며, 할인율과 배송비는 순매출을 계산한 비율과 구분한다.", "basis")
    p.h("2. 연도별 매출", page=True)
    p.table("표 1. 연도별 순매출 및 전년 대비 증감률", [["회계연도", "순매출 (백만원)", "증감률 (%)"], ["2023", ("base", "80"), "—"], ["2024", ("year", "100"), ("rate", "30")]])
    p.p("2024년에는 전년보다 순매출이 30% 늘었다. 첫 출고 주의 주문 기록에는 묶음 수량이 적게 잡혀 있으므로 주간 출고 건수만으로 연간 수익성을 판정하지는 않았다.", "result")
    p.p("주문량이 많은 묶음에는 별도로 30% 할인율을 적용했다. 할인에 참여하지 않는 주문도 같은 방식으로 배송할 수 있었으며, 캠페인 집계는 배송 실적과 따로 보관하였다.", "discount")
    p.note("discount", "할인 안내문에 적은 삼십 퍼센트는 주문 혜택이며, 순매출의 전년 대비 증가율과 무관하다.", "note")
    p.h("3. 해석과 결론", page=True)
    p.p("표의 매출액을 기준으로 보면 전년 대비 30 % 증가한 셈이다. 다만 주문 횟수와 객단가의 변화를 따로 분해하지 않았으므로 금액 차이 전체를 출고 일정의 효과로 돌릴 수 없다.", "conclusion")
    p.p("사례 검토에는 매달 같은 품목군을 넣었지만 행사 대상이 바뀐 달도 있었다. 이후 같은 기준으로 자료를 모으면 연중 주문량이 달라지는 시기와 묶음 배송의 영향을 구분할 수 있을 것이다.")
    p.p("도입 시점을 남긴 기록에도 차이가 있다. 최초 시범 출고 시기를 도입으로 볼 수도 있고, 모든 주문을 묶음 출고한 시점을 도입으로 볼 수도 있다.", "timing")
    p.h("참고문헌", level=2)
    p.p("소품 출고 기록반. 『묶음 출고 전환 일지』. 사례 연구용 가상 내부자료.")
    p.opinion("①", "증가율 계산을 다시 보세요. 순매출 표의 전년 대비 증감률이 기준입니다. 같은 증가율을 쓴 곳도 맞춰 주세요.", "fix", "표의 매출액으로 계산하면 (100−80)/80×100=25%. 주문 할인율은 관련 없다.",
              edits=[("rate", "30", ("25", "25.0")), ("abstract", "삼십 퍼센트", ("이십오 퍼센트", "25%", "25 퍼센트"), True),
                     ("result", "30%", ("25%", "25 %", "25.0%")), ("conclusion", "30 %", ("25 %", "25%", "25.0 %"), True)],
              traps=[("discount", "30%", "판촉 할인율"), ("note", "삼십 퍼센트", "주문 혜택으로 인용한 할인율")],
              calc=("growth", [("base", "80", None), ("year", "100", None)], "25", "%"))
    p.opinion("②", "시범 출고와 전면 시행이 다른데 도입 시점은 하나로 쓰세요.", "ask", "각각의 사실은 있으나 어떤 것을 도입으로 부를지 정할 수 없다.", question="시범 출고 시점과 전면 시행 시점 중 어느 쪽을 도입으로 표시할까요?", traps=[("timing", "최초 시범 출고 시기", "사실과 기준 선택을 구분")])
    p.opinion("③", "동종 소매점의 공개 사례를 찾아 비교 문단을 써 오세요.", "student", "외부 자료 확인과 새 문단 작성이 필요하다.", todo="비교할 소매점의 공개 사례를 찾아 출처를 확인하고 비교 문단을 직접 작성해 주세요.")
    p.opinion("④", "순매출은 반품을 뺀 금액이라는 정의를 꼭 남겨 두세요.", "already", "개요에 그 정의가 적혀 있다.", proof="basis")
    p.opinion("⑤", "표가 이전 초안보다 훨씬 읽기 편하네요.", "not_request", "표에 대한 칭찬이다.")
    p.opinion("⑥", "다음 지도 시간은 종전과 같습니다.", "not_request", "일정 안내다.")
    return p


def humanities():
    p = Paper(3, "『빈칸의 방』에 나타난 문턱과 기다림", "서사 읽기 · 작품 분석 리포트", 3)
    p.h("개요")
    p.p("가상의 산문 『빈칸의 방』은 화자가 비워 둔 방을 다시 찾는 과정을 다룬다. 이 글은 문을 통과하기 직전의 머뭇거림을 정지 서사로 읽고, 방의 안과 밖이 갈라지는 순간에 주목한다.", "abstract")
    p.h("1. 작품과 판본")
    p.p("해온각(1979)의 산문 『빈칸의 방』은 서로 다른 두 번의 방문을 같은 문 앞에 겹쳐 놓는다. 첫 방문에서는 문을 열지 않고 되돌아가지만, 나중 방문에서는 문을 닫아 둔 채 안쪽 소리를 기록한다. 여기서는 사건의 순서를 따라가기보다 반복되는 몸짓이 달라지는 양상을 살핀다.", "year")
    p.p("인용문은 작품에 쓰인 어휘를 그대로 옮겼다. 발췌문 바깥에서 사용하는 분석어는 인용부호를 붙이지 않아 둘을 구별하였다.", "rule")
    p.h("2. 장면 읽기", page=True)
    p.p("문 앞 장면의 정지서사는 움직임이 끊기는 순간뿐 아니라 떠나려던 인물이 귀를 기울이는 시간을 포함한다. 서술자는 방의 구조를 미리 설명하지 않고 화자의 손과 시선을 따라가도록 썼다.", "analysis")
    p.p("화자는 「아무도 읽지 않는 정지 서사를 벽에 두었다」라고 말한다. 이 문장은 산문 속에 실제로 등장하는 가상의 발화로, 분석어가 아니라 화자가 붙인 이름이다.", "quote")
    p.note("quote", "작품 속 ‘정지 서사’는 화자가 벽에 남긴 글을 부르는 말이다.", "note")
    p.table("표 1. 방문 장면의 서술 단서", [["장면", "관찰 단서", "분석 기준"], ["첫 방문", "손이 문고리에서 떨어짐", ("table", "정지 서사")], ["나중 방문", "문 안쪽의 소리를 들음", "청각 초점"]])
    p.p("문이 나오는 장면을 공간으로 나눌지 방문 순서로 나눌지에 따라 소제목이 달라진다. 두 구분 모두 설명이 가능하며 현재는 제목을 덧붙이지 않았다.")
    p.h("3. 결론", page=True)
    p.p("정지 서사는 두 방문 사이에서 화자가 같은 자리를 다르게 지각한다는 점을 드러낸다. 문을 열었는지 여부만으로 보면 이 차이를 설명하기 어렵다. 그보다는 사소한 몸짓과 듣는 자리의 변화에 주의를 기울일 필요가 있다.", "conclusion")
    p.h("참고문헌", level=2)
    p.p("해온각. (1981). 『빈칸의 방』. 빈칸총서(가상).", "edition")
    p.p("해온각. (1979). 『옆방의 의자』. 빈칸총서(가상).", "other_book")
    p.opinion("1)", "본문의 분석 용어 ‘정지 서사’를 ‘머묾 서사’로 통일하세요. 발췌문에서 화자가 쓴 말까지 바꾸지는 마세요.", "fix", "저자의 분석어만 대상이며 작품 직접 인용과 주석은 유지한다.",
              edits=[("abstract", "정지 서사", "머묾 서사"), ("analysis", "정지서사", ("머묾 서사", "머묾서사"), True),
                     ("table", "정지 서사", "머묾 서사"), ("conclusion", "정지 서사", "머묾 서사")],
              traps=[("quote", "정지 서사", "화자가 말한 직접 인용"), ("note", "정지 서사", "화자의 작품 내 호칭을 설명한 각주")])
    p.opinion("2)", "『빈칸의 방』의 본문 인용 연도를 참고문헌에 적힌 판본과 맞추세요.", "fix", "대상 작품의 참고문헌은 1981년 판본이다. 다른 작품의 1979년은 건드리지 않는다.",
              edits=[("year", "(1979)", "(1981)")], traps=[("other_book", "1979", "같은 저자의 다른 작품"), ("edition", "1981", "근거로 쓰는 참고문헌")])
    p.opinion("3)", "중간 소제목은 공간 구분으로 갈지 방문 순서로 갈지 나와 상의해 정해요.", "ask", "어느 구성으로 쓸지는 교수의 결정이 필요하다.", question="중간 소제목을 공간 구분과 방문 순서 중 어느 기준으로 붙이면 좋을까요?")
    p.opinion("4)", "직접 인용과 글쓴이의 분석어는 인용부호로 지금처럼 구별해 주세요.", "already", "인용 표기 원칙이 적혀 있고 실제 인용에도 적용되어 있다.", proof="rule")
    p.opinion("5)", "마지막 장면까지 집중해서 읽었습니다.", "not_request", "원고에 대한 감상이다.")
    return p


def english():
    p = Paper(4, "Reading a Timetable at a Glance", "A small task-based study of a fictional noticeboard", 2)
    p.h("Abstract")
    p.p("We evaluated a plain-text timetable designed for a shared noticeboard. The main task was completed by 120 participants. The study distinguished identifying the next departure from explaining how it was found. Confidence in an answer was not used to decide whether the answer was correct.", "abstract")
    p.h("1. Method")
    p.p("The dataset used in the reported analysis contains records from 118 participants, each with a complete response sheet. Facilitators followed the same wording when introducing the task. Participants saw a printed timetable and marked the next departure on separate sheets.", "actual")
    p.p("Blank responses were recorded separately from incorrect choices. For a worked example, see Table 1. No identifying information was collected.", "method")
    p.p("The demonstration timetable covered a 120-minute window. The fictional route labels were not associated with actual services.", "window")
    p.note("window", "The 120-minute window is part of the stimulus rather than a measurement of task duration.", "note")
    p.table("Table 1. Example items from the printed timetable", [["Item", "Printed entry"], ["Cove route", "East gate"], ["Spur route", "Plaza"]])
    p.h("2. Results", page=True)
    p.p("The summary for the 120 participants is given in Table 1. The comments show that some readers used the destination label first, while others located the departure column first.", "result")
    p.table("Table 2. Completed response sheets included in the analysis", [["Measure", "Count"], ["Complete sheets", ("total", "118")], ["Incomplete sheets retained for audit only", "2"]])
    p.h("3. Discussion")
    p.p("The task performance of one hundred and twenty participants was considered when discussing the timetable. These observations concern the arrangement of one printed board; they do not show whether the same ordering helps when the board is updated while people are reading it.", "conclusion")
    p.p("Several respondents reported checking the destination after reading the departure. More detailed accounts of reading order would require coding the full observation notes, which are not reproduced here.")
    p.h("References", level=2)
    p.p("Noticeboard Task Materials Group. Sample boards and coding sheet. Fictional study material.")
    p.opinion("(1)", "분석 인원은 Methods와 표의 완료 응답 수에 맞추세요. 결과와 결론에도 같은 인원으로 써 주세요.", "fix", "실제 분석 인원은 118명이고 초록도 같은 모집단을 가리킨다.",
              edits=[("abstract", "120 participants", "118 participants"), ("result", "120 participants", "118 participants"),
                     ("conclusion", "one hundred and twenty participants", ("118 participants", "one hundred and eighteen participants"), True)],
              traps=[("window", "120-minute", "자극물의 운행 시간 범위"), ("note", "120-minute", "시간 범위를 설명한 각주"), ("actual", "118 participants", "방법에 적힌 근거값")])
    p.opinion("(2)", "Results 첫 문장이 가리키는 표 번호만 바로잡으세요. 응답 매수 표를 말하는 겁니다.", "fix", "결과는 표 2를 말한다. 방법의 예시는 표 1이 맞다.",
              edits=[("result", "Table 1", "Table 2")], traps=[("method", "Table 1", "자극물 예시를 가리키는 정확한 참조")])
    p.opinion("(3)", "읽는 순서 차이가 있는지 전체 관찰 기록을 코딩해서 비교해 보세요.", "student", "원자료가 생략되어 있으므로 학생만 코딩·분석할 수 있다.", reanalysis=True, todo="전체 관찰 기록을 찾아 읽기 순서를 코딩하고 결과를 다시 분석해 주세요.")
    p.opinion("(4)", "개인 식별 정보를 수집하지 않았다는 문장을 남겨 주세요.", "already", "방법에 그 문장이 있다.", proof="method")
    p.opinion("(5)", "영어 문장이 대체로 명료합니다.", "not_request", "영어 문체에 대한 칭찬이다.")
    return p


def thesis():
    from .thesis import thesis

    return thesis()


PAPERS = (engineering, business, humanities, english, thesis)
