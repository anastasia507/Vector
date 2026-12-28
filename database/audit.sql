
SELECT 'universities' AS table_name, count(*) FROM universities
UNION ALL SELECT 'programs', count(*) FROM programs
UNION ALL SELECT 'program_statistics', count(*) FROM program_statistics
UNION ALL SELECT 'categories', count(*) FROM categories
UNION ALL SELECT 'program_categories', count(*) FROM program_categories
UNION ALL SELECT 'subjects', count(*) FROM subjects
UNION ALL SELECT 'exam_groups', count(*) FROM exam_groups
UNION ALL SELECT 'exam_options', count(*) FROM exam_options;

SELECT u.name, count(p.id) AS programs,
 count(p.id) FILTER (WHERE nullif(trim(p.code),'') IS NULL) AS missing_code,
 count(p.id) FILTER (WHERE nullif(trim(p.name),'') IS NULL) AS missing_name,
 count(p.id) FILTER (WHERE nullif(trim(p.program_name),'') IS NULL) AS missing_profile,
 count(p.id) FILTER (WHERE nullif(trim(p.institute),'') IS NULL) AS missing_institute,
 count(p.id) FILTER (WHERE nullif(trim(p.form),'') IS NULL) AS missing_form,
 count(p.id) FILTER (WHERE p.education_level IS NULL) AS missing_level,
 count(p.id) FILTER (WHERE p.price IS NULL) AS missing_price,
 count(p.id) FILTER (WHERE p.budget_places IS NULL) AS missing_budget,
 count(p.id) FILTER (WHERE p.paid_places IS NULL) AS missing_paid,
 count(p.id) FILTER (WHERE p.passing_score IS NULL) AS missing_score,
 count(p.id) FILTER (WHERE p.passing_score_paid IS NULL) AS missing_paid_score,
 count(p.id) FILTER (WHERE NOT EXISTS (SELECT 1 FROM exam_groups g JOIN exam_options o ON o.group_id=g.id WHERE g.program_id=p.id)) AS missing_exams,
 count(p.id) FILTER (WHERE NOT EXISTS (SELECT 1 FROM program_statistics s WHERE s.program_id=p.id AND (s.passing_score IS NOT NULL OR s.passing_score_paid IS NOT NULL OR s.average_score IS NOT NULL))) AS missing_statistics
FROM universities u LEFT JOIN programs p ON p.university_id=u.id GROUP BY u.id,u.name ORDER BY u.name;

SELECT g.id,g.program_id,g.required_count,count(o.subject_id) AS options
FROM exam_groups g LEFT JOIN exam_options o ON o.group_id=g.id
GROUP BY g.id HAVING g.program_id IS NULL OR g.required_count < 1 OR count(o.subject_id)<g.required_count;
SELECT * FROM exam_options WHERE min_score_budget NOT BETWEEN 0 AND 100 OR min_score_paid NOT BETWEEN 0 AND 100;
SELECT id,code,name,price FROM programs WHERE price > 0 AND price < 1000;
SELECT * FROM program_statistics WHERE program_id IS NULL;
SELECT exam_type,count(*) FROM subjects GROUP BY exam_type;
SELECT university_id,code,program_name,form,count(*) FROM programs GROUP BY university_id,code,program_name,form HAVING count(*)>1;
