"""解析器泛化回归：用多种「不同排版风格」的试卷验证解析不挑卷。

覆盖此前只能靠运气成立的几点：
- 章节标题写法：第一部分 / 第1部分 / Part 1 / Section A / 一、阅读理解
- 题型名称变体：信息匹配、选词填空、用所给词的适当形式、汉译英
- 答案格式：判断题 T/F、多选 AC、词答案、八选项 A-H
- 无关键词标题时的结构特征兜底推断
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parsers import clean_text, parse_answer_text, structure_exam  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def types_of(text, name="t"):
    exam = structure_exam(clean_text(text), name)
    return exam, [q["type"] for q in exam["questions"]]


print("=== 1. 章节标题：第1部分（阿拉伯数字） ===")
T1 = """
第1部分 听力
听下面5段对话或独白。每段对话或独白后有几个小题，从题中所给的A、B、C三个选项中选出最佳选项。
1. What is the man doing?
A. Washing his car.
B. Parking his car.
C. Driving his car.
2. Where are they now?
A. At a hospital.
B. At a station.
C. At a bookstore.

第2部分 阅读
阅读下面短文，从每题所给的A、B、C、D四个选项中选出最佳选项。
Text A
Museums are among the most popular places to visit for people of all ages. They provide a chance to learn about history and culture. Many museums also offer special exhibitions for children, making them a great place for a family trip. Visiting a museum can be both educational and entertaining.
3. What do museums provide?
A. A chance to learn about history.
B. Free food.
C. Cheap tickets.
D. Beautiful gardens.
"""
exam, ts = types_of(T1, "数字章节卷")
check("识别出 3 题", len(exam["questions"]) == 3, f"实际 {len(exam['questions'])}")
check("含听力题", "listening" in ts, str(ts))
check("含阅读题", "reading" in ts, str(ts))

print("\n=== 2. 章节标题：Part 1 / Section A（英文） ===")
T2 = """
Part 1 Listening
Listen to the conversation and choose the best answer.
1. What's the woman doing?
A. Cooking dinner.
B. Buying clothes.
C. Reading a book.
D. Driving a car.

Section A Reading
Read the passage and answer the questions.
Passage
The ancient library was once the largest in the world. It held thousands of scrolls, carefully catalogued by scholars who worked there for decades. The building itself was a marvel of engineering for its time.
2. What did the library hold?
A. Thousands of scrolls.
B. Ancient paintings.
C. Gold coins.
D. Maps.
"""
exam, ts = types_of(T2, "英文章节卷")
check("识别出 2 题", len(exam["questions"]) == 2, f"实际 {len(exam['questions'])}")
check("含阅读题", "reading" in ts, str(ts))

print("\n=== 3. 题型名称变体：信息匹配 / 选词填空 / 汉译英 ===")
T3 = """
一、阅读理解
阅读下面短文，根据短文内容，从每题所给的选项中选出最佳选项。
Technology has changed the way people communicate. A message can now be sent across the world in seconds. While this convenience brings many benefits, it also creates new challenges for people who prefer face-to-face conversation.
1. What is the main idea of the passage?
A. Technology helps communication.
B. People should stop using phones.
C. Letters are still popular.
D. Email is outdated.

二、选词填空
阅读下面短文，从短文后的选项中选出可以填入空白处的最佳选项。
A. decide B. reach C. realize D. support
The team worked together to 1 the goal. They knew that hard work would 2 them through difficult times.

三、汉译英
我昨天在图书馆遇见了我的老朋友，我们聊了很久。
"""
exam, ts = types_of(T3, "题型变体卷")
check("至少解析出 4 题（1 阅读 + 2 选词填空 + 1 翻译）", len(exam["questions"]) >= 4, f"实际 {len(exam['questions'])}")
check("含阅读题", "reading" in ts, str(ts))
check("含填空类题", any(t in ("cloze", "fill", "seven_choose_five") for t in ts), str(ts))
check("翻译章节能出题", "translation" in ts, str(ts))
check("题干不含试卷说明", not any("阅读下面短文" in q["stem"] for q in exam["questions"]),
      str([q["stem"][:30] for q in exam["questions"]]))

print("\n=== 4. 答案格式泛化 ===")
check("判断题 T/F", parse_answer_text("1. T  2. F  3. T") == {"1": "T", "2": "F", "3": "T"},
      str(parse_answer_text("1. T  2. F  3. T")))
check("多选 AC", parse_answer_text("1. AC  2. B") == {"1": "AC", "2": "B"},
      str(parse_answer_text("1. AC  2. B")))
check("八选项 A-H", parse_answer_text("1. H") == {"1": "H"}, str(parse_answer_text("1. H")))
check("区间答案 36-40 CFADB",
      parse_answer_text("36-40 CFADB") == {"36": "C", "37": "F", "38": "A", "39": "D", "40": "B"},
      str(parse_answer_text("36-40 CFADB")))
check("词答案 56. to be held", parse_answer_text("56. to be held").get("56") == "to be held",
      str(parse_answer_text("56. to be held")))

print("\n=== 5. 无关键词标题 → 结构特征兜底 ===")
T5 = """
某栏目的说明文字
1. What is the man's job?
A. A teacher.
B. A doctor.
C. A driver.
D. A cook.
2. How does the woman feel?
A. Happy.
B. Sad.
C. Excited.
D. Calm.
"""
exam, ts = types_of(T5, "无标题卷")
check("兜底推断出题型", ts and ts[0] != "other", str(ts))

print("\n=== 6. 中文序号章节 + 十一 ===")
T6 = """
一、阅读理解
阅读下面短文，从每题所给的A、B、C、D四个选项中选出最佳选项。
Reading helps people build a larger vocabulary and improves concentration. It also opens the door to cultures and ideas far beyond one's own experience.
1. What does reading improve?
A. Concentration.
B. Cooking.
C. Swimming.
D. Driving.

十一、语法填空
阅读下面短文，在空白处填入 1 个适当的单词或括号内单词的正确形式。
Reading is a habit that 1 (build) over time. The more you read, the 2 (easy) it becomes.
"""
exam, ts = types_of(T6, "中文序号卷")
check("识别出 3 题", len(exam["questions"]) == 3, f"实际 {len(exam['questions'])}")
check("含阅读题", "reading" in ts, str(ts))

print(f"\n=== 总结 ===\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
