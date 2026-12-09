-- 备用片借用：三个班同借一对备用片，每轮三班并发申请
-- 低频差沿用项目既有约定，以 0..1 比率存储（0.08 即 8 个百分点）。
CREATE TABLE spare_piece_sets (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    -- 一对备用片拆成左右两边，分别可被不同班级许诺
    left_piece text NOT NULL UNIQUE,
    right_piece text NOT NULL UNIQUE,
    CHECK(left_piece <> right_piece)
);

CREATE TABLE spare_loan_rounds (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    spare_set_id bigint NOT NULL REFERENCES spare_piece_sets(id),
    round_no integer NOT NULL CHECK(round_no >= 1),
    state text NOT NULL DEFAULT 'open' CHECK(state IN ('open','allocated')),
    created_at timestamptz NOT NULL DEFAULT now(),
    allocated_at timestamptz,
    UNIQUE(spare_set_id, round_no)
);

CREATE TABLE spare_piece_applications (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    round_id bigint NOT NULL REFERENCES spare_loan_rounds(id),
    class_role text NOT NULL CHECK(class_role IN ('morning','evening_a','evening_b')),
    clamp_id text NOT NULL,
    -- 试敲都清晰，登记低频差（比率），资格判定只看这一项
    bass_delta double precision NOT NULL CHECK(bass_delta >= 0 AND bass_delta <= 1),
    bass_limit double precision NOT NULL CHECK(bass_limit >= 0 AND bass_limit <= 1),
    -- 资格判定（含限值：压线 0.08 合格，超一点即不合格）
    eligible boolean NOT NULL,
    ineligible_reason text,
    -- 同一片只许诺给一个班：exclusion 约束保证同一轮内一片不会出现两行 grant
    granted boolean NOT NULL DEFAULT false,
    granted_piece text CHECK(granted_piece IN ('left','right')),
    decision text NOT NULL DEFAULT 'pending'
        CHECK(decision IN ('pending','granted','empty','ineligible')),
    idempotency_key text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz,
    UNIQUE(round_id, class_role),
    UNIQUE(round_id, idempotency_key)
);

-- 借片互斥：同一轮、同一边片至多一行许诺（partial exclusion index）
CREATE UNIQUE INDEX spare_piece_no_double_booking
    ON spare_piece_applications(round_id, granted_piece)
    WHERE granted = true;
