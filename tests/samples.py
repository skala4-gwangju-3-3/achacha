"""시험에 함께 쓰는 지어낸 원고."""

from doejipi.schema import Block, Document


def make(items) -> Document:
    """("heading", 글) / ("para", 글) / ("caption", 글) / ("table", [[...]]) / ("footnote", 글)"""
    blocks, section, p, t, f = [], (), 0, 0, 0
    for kind, value in items:
        if kind == "table":
            t += 1
            for r, row in enumerate(value, 1):
                for c, text in enumerate(row, 1):
                    blocks.append(Block(f"t{t}r{r}c{c}p0", "cell", str(text), section, True, f"t{t}", r, c))
        elif kind == "footnote":
            f += 1
            blocks.append(Block(f"fn{f}p0", "footnote", value, section, False))
        else:
            if kind == "heading":
                section = (value,)
            blocks.append(Block(f"p{p}", kind, value, section))
            p += 1
    return Document("시험 원고", blocks)


def survey() -> Document:
    """150부 배포, 120부 회수, 118명 분석. 초록과 결론만 120명으로 잘못 적혀 있다."""
    return make(
        [
            ("heading", "초록"),  # p0
            ("para", "본 연구는 도서관 이용자 120명을 분석하여 이용 만족도를 살펴보았다."),  # p1
            ("heading", "1. 연구 방법"),  # p2
            ("para", "설문지 150부를 배포하여 120부를 회수하였고(회수율 80.0%), 불성실 응답 2부를 제외한 118명을 분석하였다."),  # p3
            ("para", "설문에는 120분이 주어졌으며 5점 척도를 사용하였다."),  # p4
            ("caption", "표 1. 응답자 특성 (N=118)"),  # p5
            ("table", [["구분", "인원(명)", "비율(%)"], ["남", "59", "50.0"], ["여", "59", "50.0"], ["합계", "118", "100.0"]]),
            ("heading", "2. 연구 결과"),  # p6
            ("para", "이용 만족도의 평균은 3.84(SD=0.62)였고, 성별 차이는 유의하였다(t=2.31, p<.05)."),  # p7
            ("caption", "표 2. 성별에 따른 이용 만족도"),  # p8
            ("table", [["구분", "N", "평균", "표준편차"], ["남", "59", "3.71", "0.60"], ["여", "59", "3.97", "0.61"]]),
            ("heading", "3. 결론"),  # p9
            ("para", "이용자 백이십 명을 분석한 결과 이용만족도가 높게 나타났다. 이는 김가온(2023)의 결과와 같다."),  # p10
            ("footnote", "응답자 120명 가운데 일부는 재방문자이다."),
            ("heading", "참고문헌"),  # p11
            ("para", "김가온(2023). 도서관 서비스 연구. 가온학회지, 12(3), 1-20."),  # p12
        ]
    )
